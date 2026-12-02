from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib, Gtk, Pango

from ..core.page_ranges import PageRangeError, PageSelection, all_pages, parse_page_range
from ..models import MediaOption, PreparedJob, PrinterCapabilities, ReprintResult
from ..util.async_runner import AsyncRunner
from ..util.i18n import _
from .dialogs import show_message
from .widgets import labeled_button, set_button_content


_SCALING_LABELS = {
    "auto": "Automatic",
    "auto-fit": "Automatic fit",
    "fit": "Fit to printable area",
    "fill": "Fill printable area",
    "none": "Actual size",
}

_MEDIA_SELECTOR_WIDTH_CHARS = 24


def _setup_bounded_dropdown_item(
    _factory: Gtk.SignalListItemFactory,
    list_item: Gtk.ListItem,
    width_chars: int,
) -> None:
    list_item.set_child(
        Gtk.Label(
            xalign=0,
            width_chars=width_chars,
            max_width_chars=width_chars,
            ellipsize=Pango.EllipsizeMode.END,
            single_line_mode=True,
        )
    )


def _bind_bounded_dropdown_item(
    _factory: Gtk.SignalListItemFactory,
    list_item: Gtk.ListItem,
) -> None:
    label = list_item.get_child()
    item = list_item.get_item()
    if not isinstance(label, Gtk.Label):
        return
    text = item.get_string() if item is not None else ""
    label.set_label(text)
    label.set_tooltip_text(text or None)


def _bound_dropdown_selection(dropdown: Gtk.DropDown, width_chars: int) -> None:
    """Keep the selected value compact without shortening the popup list."""
    popup_factory = dropdown.get_list_factory() or dropdown.get_factory()
    selected_factory = Gtk.SignalListItemFactory()
    selected_factory.connect("setup", _setup_bounded_dropdown_item, width_chars)
    selected_factory.connect("bind", _bind_bounded_dropdown_item)
    dropdown.set_factory(selected_factory)
    if popup_factory is not None:
        dropdown.set_list_factory(popup_factory)


def _scaling_label(value: str) -> str:
    markers = {
        "auto": _("Automatic"),
        "auto-fit": _("Automatic fit"),
        "fit": _("Fit to printable area"),
        "fill": _("Fill printable area"),
        "none": _("Actual size"),
    }
    return markers.get(value, _SCALING_LABELS.get(value, value))


class ReprintDialog(Adw.Dialog):
    def __init__(
        self,
        prepared: PreparedJob,
        printers: list[str],
        capabilities: dict[str, PrinterCapabilities],
        service: object,
        runner: AsyncRunner,
        on_complete: Callable[[ReprintResult], object],
    ) -> None:
        super().__init__(title=_("Reprint"), content_width=980, content_height=680)
        self.prepared = prepared
        self.printers = printers
        self.capabilities = capabilities
        self.service = service
        self.runner = runner
        self.on_complete = on_complete
        self._media_options: list[MediaOption] = []
        self._scaling_values: list[str] = []
        self._preview_pages: tuple[int, ...] = ()
        self._preview_position = 0
        self._preview_generation = 0
        self._preview_cache: dict[int, Path] = {}
        self._preview_pending: set[int] = set()
        self._closed = False
        self.connect("closed", self._preview_closed)
        self._preview_timeout: int | None = None
        self._updating_controls = False
        self._converting_postscript = False
        self._flexible_supported = prepared.preview_kind == "postscript" or bool(
            prepared.printable_path
            and prepared.preview_kind not in {"raw", "multiple", "postscript"}
        )

        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar()
        toolbar.add_top_bar(header)
        self.print_button = labeled_button(
            _("Print"),
            "pycups-document-print-symbolic",
            css_classes=["suggested-action"],
        )
        self.print_button.connect("clicked", self._print)
        header.pack_end(self.print_button)

        paned = Gtk.Paned(orientation=Gtk.Orientation.HORIZONTAL, wide_handle=True)
        paned.set_position(530)
        paned.set_resize_start_child(True)
        paned.set_shrink_start_child(False)
        paned.set_resize_end_child(False)
        paned.set_shrink_end_child(False)
        paned.set_start_child(self._build_preview())
        paned.set_end_child(self._build_options())
        toolbar.set_content(paned)
        self.set_child(toolbar)

        self._select_original_printer()
        self._load_destination_options()
        self._update_mode()
        self._schedule_preview()

    def _custom_mode_description(self) -> str:
        if self.prepared.preview_kind == "postscript":
            return _("Converts to PDF to unlock print options.")
        if any(doc.is_postscript for doc in self.prepared.documents):
            return _("Reuses the PDF already prepared.")
        return _("Choose printer, paper, scale, copies or pages.")

    @staticmethod
    def _add_mode_row(
        group: Adw.PreferencesGroup, title: str, subtitle: str,
        origin: str, destination: str,
    ) -> tuple[Gtk.CheckButton, Adw.ActionRow]:
        row = Adw.ActionRow(title=title, subtitle=subtitle, use_markup=False)
        choice = Gtk.CheckButton(valign=Gtk.Align.CENTER)
        choice.update_property([Gtk.AccessibleProperty.LABEL], [title])
        row.add_prefix(choice)
        row.set_activatable_widget(choice)
        formats = Gtk.Box(spacing=4, valign=Gtk.Align.CENTER)
        for index, name in enumerate((origin, destination)):
            if index:
                formats.append(Gtk.Label(label="→", css_classes=["dim-label"]))
            badge = Gtk.Frame()
            badge.set_child(Gtk.Label(
                label=name, css_classes=["caption-heading"],
                margin_start=5, margin_end=5, margin_top=3, margin_bottom=3,
            ))
            formats.append(badge)
        formats.set_tooltip_text(f"{origin} → {destination}")
        row.add_suffix(formats)
        group.add(row)
        return choice, row

    def _build_options(self) -> Gtk.Widget:
        page = Adw.PreferencesPage()

        mode_group = Adw.PreferencesGroup(
            title=_("Reprint mode"),
            description=_("Original format → print format"),
        )
        formats = {
            "PS" if doc.is_postscript else "PDF" if doc.is_pdf else
            doc.mime_type.split("/")[-1].upper()
            for doc in self.prepared.documents
        }
        origin = next(iter(formats)) if len(formats) == 1 else _("Mixed") if formats else "?"
        converts_ps = any(doc.is_postscript for doc in self.prepared.documents)
        self.exact_row, _row = self._add_mode_row(
            mode_group, _("Reprint with original settings"),
            _("Original printer, all pages and one copy."),
            origin, origin,
        )
        self.exact_row.set_active(True)
        if self._flexible_supported:
            custom_mode, self._custom_mode_row = self._add_mode_row(
                mode_group, _("Customize reprint"),
                self._custom_mode_description(),
                origin, "PDF" if converts_ps else origin,
            )
            custom_mode.set_group(self.exact_row)
        else:
            self._custom_mode_row = None
            self.exact_row.set_sensitive(False)
        self.exact_row.connect("toggled", self._exact_mode_changed)
        page.add(mode_group)

        destination_group = Adw.PreferencesGroup(title=_("Destination"))
        printer_row = Adw.ActionRow(title=_("Printer"))
        self.printer_dropdown = Gtk.DropDown.new_from_strings(self.printers)
        self.printer_dropdown.set_valign(Gtk.Align.CENTER)
        self.printer_dropdown.connect("notify::selected", self._printer_changed)
        printer_row.add_suffix(self.printer_dropdown)
        destination_group.add(printer_row)

        self.media_row = Adw.ActionRow(
            title=_("Target paper"),
            subtitle=_("Paper sizes reported by the selected destination."),
        )
        self.media_dropdown = Gtk.DropDown.new_from_strings([_("Printer default")])
        self.media_dropdown.set_valign(Gtk.Align.CENTER)
        _bound_dropdown_selection(self.media_dropdown, _MEDIA_SELECTOR_WIDTH_CHARS)
        self.media_dropdown.connect("notify::selected", self._options_changed)
        self.media_row.add_suffix(self.media_dropdown)
        destination_group.add(self.media_row)

        self.scaling_row = Adw.ActionRow(
            title=_("Scale"),
            subtitle=_("The same print-scaling option is sent to CUPS."),
        )
        self.scaling_dropdown = Gtk.DropDown.new_from_strings([_("Fit to printable area")])
        self.scaling_dropdown.set_valign(Gtk.Align.CENTER)
        self.scaling_dropdown.connect("notify::selected", self._options_changed)
        self.scaling_row.add_suffix(self.scaling_dropdown)
        destination_group.add(self.scaling_row)

        copies_adjustment = Gtk.Adjustment(
            value=1, lower=1, upper=999, step_increment=1, page_increment=10
        )
        self.copies_row = Adw.SpinRow(title=_("Copies"), adjustment=copies_adjustment)
        self.copies_row.connect("notify::value", self._options_changed)
        destination_group.add(self.copies_row)
        page.add(destination_group)

        pages_group = Adw.PreferencesGroup(title=_("Pages"))
        self.all_pages_row = Adw.SwitchRow(title=_("Print all pages"), active=True)
        self.all_pages_row.connect("notify::active", self._pages_mode_changed)
        pages_group.add(self.all_pages_row)

        total = self.prepared.total_pages
        subtitle = (
            _("Examples: 3, 2-5, or 1,4,7-10 · {total} pages available").format(total=total)
            if total
            else _("Page selection is available only when the retained document is a readable PDF.")
        )
        range_row = self.range_row = Adw.ActionRow(title=_("Page range"), subtitle=subtitle)
        self.range_entry = Gtk.Entry(
            placeholder_text=_("Example: 1,4,7-10"),
            width_chars=18,
            valign=Gtk.Align.CENTER,
            sensitive=False,
        )
        self.range_entry.connect("activate", self._print)
        self.range_entry.connect("changed", self._range_changed)
        range_row.add_suffix(self.range_entry)
        pages_group.add(range_row)
        page.add(pages_group)

        note_group = Adw.PreferencesGroup()
        note_group.add(
            Adw.ActionRow(
                title=_("Preview is an approximation"),
                subtitle=_(
                    "It uses the paper dimensions, printable margins, and scaling advertised by CUPS. "
                    "The printer driver may still apply finishing or hardware-specific adjustments."
                ),
                icon_name="pycups-dialog-information-symbolic",
            )
        )
        page.add(note_group)

        scroller = Gtk.ScrolledWindow(vexpand=True, hscrollbar_policy=Gtk.PolicyType.NEVER)
        scroller.set_child(page)
        return scroller

    def _build_preview(self) -> Gtk.Widget:
        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        root.set_margin_top(18)
        root.set_margin_bottom(18)
        root.set_margin_start(18)
        root.set_margin_end(18)

        title = Gtk.Label(label=_("Reprint preview"), xalign=0, css_classes=["title-2"])
        root.append(title)

        self.preview_stack = Gtk.Stack(vexpand=True, hexpand=True)
        self.preview_stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        loading = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        loading.set_valign(Gtk.Align.CENTER)
        spinner = Gtk.Spinner(spinning=True, width_request=32, height_request=32)
        spinner.set_halign(Gtk.Align.CENTER)
        loading.append(spinner)
        self.preview_loading_label = Gtk.Label(css_classes=["dim-label"])
        loading.append(self.preview_loading_label)
        self.preview_stack.add_named(loading, "loading")

        self.preview_picture = Gtk.Picture(
            can_shrink=True,
            content_fit=Gtk.ContentFit.CONTAIN,
            alternative_text=_("Target-sheet reprint preview"),
        )
        picture_scroller = Gtk.ScrolledWindow(vexpand=True, hexpand=True)
        picture_scroller.set_child(self.preview_picture)
        self.preview_stack.add_named(picture_scroller, "picture")

        self.preview_status = Adw.StatusPage(
            icon_name="pycups-document-print-preview-symbolic",
            title=_("Preview unavailable"),
        )
        self.convert_button = labeled_button(_("Convert and preview"), "pycups-document-send-symbolic")
        self.convert_button.set_halign(Gtk.Align.CENTER)
        self.convert_button.connect("clicked", self._convert_postscript)
        self.preview_status.set_child(self.convert_button)
        self.preview_stack.add_named(self.preview_status, "status")
        root.append(self.preview_stack)

        controls = Gtk.Box(spacing=8, halign=Gtk.Align.CENTER)
        self.previous_button = Gtk.Button(
            icon_name="pycups-go-previous-symbolic", tooltip_text=_("Previous selected page")
        )
        self.previous_button.connect("clicked", lambda _button: self._move_preview(-1))
        controls.append(self.previous_button)
        self.preview_page_label = Gtk.Label(label=_("Page 1"))
        controls.append(self.preview_page_label)
        self.next_button = Gtk.Button(
            icon_name="pycups-go-next-symbolic", tooltip_text=_("Next selected page")
        )
        self.next_button.connect("clicked", lambda _button: self._move_preview(1))
        controls.append(self.next_button)
        root.append(controls)
        return root

    def _select_original_printer(self) -> None:
        if self.prepared.job.printer in self.printers:
            self.printer_dropdown.set_selected(self.printers.index(self.prepared.job.printer))

    def _selected_printer(self) -> str | None:
        item = self.printer_dropdown.get_selected_item()
        return item.get_string() if item is not None else None

    def _printer_changed(self, *_args: object) -> None:
        if self._updating_controls:
            return
        self._load_destination_options()
        self._options_changed()

    def _load_destination_options(self) -> None:
        printer = self._selected_printer()
        capability = self.capabilities.get(printer or "")
        self._media_options = list(capability.media_options) if capability else []
        if self._media_options:
            labels = [
                f"{item.display_name} · {item.dimensions_text}"
                if item.dimensions_text
                else item.display_name
                for item in self._media_options
            ]
        else:
            labels = [_("Printer default (size unavailable)")]
        self._updating_controls = True
        try:
            self.media_dropdown.set_model(Gtk.StringList.new(labels))
            media_index = 0
            if capability and capability.default_media_keyword:
                for index, item in enumerate(self._media_options):
                    if item.keyword == capability.default_media_keyword:
                        media_index = index
                        break
            self.media_dropdown.set_selected(media_index)

            self._scaling_values = list(
                capability.scaling_supported if capability else ("fit", "fill", "none")
            )
            self.scaling_dropdown.set_model(
                Gtk.StringList.new([_scaling_label(value) for value in self._scaling_values])
            )
            scaling_index = 0
            if capability and capability.default_scaling in self._scaling_values:
                scaling_index = self._scaling_values.index(capability.default_scaling)
            self.scaling_dropdown.set_selected(scaling_index)
        finally:
            self._updating_controls = False
        self._update_media_tooltip()

    def _selected_media(self) -> MediaOption | None:
        index = int(self.media_dropdown.get_selected())
        return self._media_options[index] if index < len(self._media_options) else None

    def _update_media_tooltip(self) -> None:
        item = self.media_dropdown.get_selected_item()
        text = item.get_string() if item is not None else None
        self.media_dropdown.set_tooltip_text(text)

    def _selected_scaling(self) -> str:
        index = int(self.scaling_dropdown.get_selected())
        return self._scaling_values[index] if index < len(self._scaling_values) else "fit"

    def _exact_mode_changed(self, *_args: object) -> None:
        if self._updating_controls:
            return
        if self.exact_row.get_active():
            self._updating_controls = True
            try:
                self._select_original_printer()
                self.copies_row.set_value(1)
                self.all_pages_row.set_active(True)
            finally:
                self._updating_controls = False
            self._load_destination_options()
        self._update_mode()
        self._schedule_preview()

    def _update_mode(self) -> None:
        exact = self.exact_row.get_active()
        ready = self.prepared.preview_kind != "postscript"
        flexible = self._flexible_supported and not exact and ready
        self.print_button.set_sensitive(exact or ready)
        self.printer_dropdown.set_sensitive(flexible)
        self.media_dropdown.set_sensitive(flexible)
        self.scaling_dropdown.set_sensitive(flexible)
        self.copies_row.set_sensitive(flexible)
        self.all_pages_row.set_sensitive(flexible and self.prepared.supports_page_selection)
        self.range_entry.set_sensitive(
            flexible
            and self.prepared.supports_page_selection
            and not self.all_pages_row.get_active()
        )

    def _pages_mode_changed(self, *_args: object) -> None:
        if self._updating_controls:
            return
        self._update_mode()
        if self.range_entry.get_sensitive():
            self.range_entry.grab_focus()
        self._preview_position = 0
        self._schedule_preview()

    def _range_changed(self, *_args: object) -> None:
        if self._updating_controls:
            return
        self._preview_position = 0
        self._schedule_preview()

    def _options_changed(self, *_args: object) -> None:
        if self._updating_controls:
            return
        self._update_media_tooltip()
        self._update_mode()
        self._schedule_preview()

    def _selection(self) -> PageSelection | None:
        if not self.prepared.total_pages:
            return None
        if self.all_pages_row.get_active():
            return all_pages(self.prepared.total_pages)
        return parse_page_range(self.range_entry.get_text(), self.prepared.total_pages)

    def _schedule_preview(self) -> None:
        if self._closed:
            return
        self._preview_generation += 1
        self._preview_cache.clear()
        self._preview_pending.clear()
        if self._preview_timeout is not None:
            GLib.source_remove(self._preview_timeout)
        self._preview_timeout = GLib.timeout_add(180, self._start_preview)

    def _start_preview(self) -> bool:
        self._preview_timeout = None
        self.convert_button.set_visible(False)
        if self.prepared.preview_kind == "postscript":
            if not self.exact_row.get_active():
                self._convert_postscript()
            elif not self._converting_postscript:
                self.preview_status.set_title(_("PostScript preview"))
                self.preview_status.set_description(
                    _("Convert a temporary copy to preview. Exact restart uses the original PS.")
                )
                self.convert_button.set_visible(True)
                self.preview_stack.set_visible_child_name("status")
            self.previous_button.set_sensitive(False)
            self.next_button.set_sensitive(False)
            return GLib.SOURCE_REMOVE
        if not self.prepared.supports_page_selection:
            self.preview_status.set_title(_("Target-sheet preview unavailable"))
            self.preview_status.set_description(
                _("The retained job is not a readable PDF. Exact restart may still be available.")
            )
            self.preview_stack.set_visible_child_name("status")
            self.previous_button.set_sensitive(False)
            self.next_button.set_sensitive(False)
            return GLib.SOURCE_REMOVE
        try:
            selection = self._selection()
        except PageRangeError as error:
            self.preview_status.set_title(_("Enter a valid page range"))
            self.preview_status.set_description(str(error))
            self.preview_stack.set_visible_child_name("status")
            return GLib.SOURCE_REMOVE
        if selection is None or not selection.pages:
            return GLib.SOURCE_REMOVE
        self._preview_pages = selection.pages
        self._preview_position = min(self._preview_position, len(self._preview_pages) - 1)
        page_number = self._preview_pages[self._preview_position]
        self._update_preview_controls(page_number)
        cached = self._preview_cache.get(page_number)
        if cached is not None:
            self._show_preview_page(cached)
        else:
            self.preview_loading_label.set_text(_("Composing target sheet…"))
            self.preview_stack.set_visible_child_name("loading")
            self._request_preview_page(page_number)
        return GLib.SOURCE_REMOVE

    def _request_preview_page(self, page_number: int) -> None:
        if page_number in self._preview_pending:
            return
        self._preview_pending.add(page_number)
        exact = self.exact_row.get_active()
        media = None if exact else self._selected_media()
        scaling = "none" if exact else self._selected_scaling()
        generation = self._preview_generation
        prepared = self.prepared
        self.runner.submit(
            lambda: self.service.create_reprint_preview(
                prepared,
                page_number=page_number,
                media=media,
                scaling=scaling,
            ),
            lambda path: self._preview_ready(path, generation, page_number),
            lambda error: self._preview_failed(error, generation, page_number),
        )

    def _preview_closed(self, *_args: object) -> None:
        self._closed = True
        self._preview_generation += 1
        if self._preview_timeout is not None:
            GLib.source_remove(self._preview_timeout)
            self._preview_timeout = None

    def _convert_postscript(self, *_args: object) -> None:
        if self._converting_postscript or self.prepared.preview_kind != "postscript":
            return
        self._converting_postscript = True
        self.preview_loading_label.set_text(_("Converting PostScript to PDF…"))
        self.preview_stack.set_visible_child_name("loading")
        prepared = self.prepared
        self.runner.submit(
            lambda: self.service.convert_postscript(prepared),
            self._postscript_ready,
            self._postscript_failed,
        )

    def _postscript_ready(self, converted: PreparedJob) -> None:
        if self._closed:
            return
        self._converting_postscript = False
        self.prepared = converted
        if self._custom_mode_row is not None:
            self._custom_mode_row.set_subtitle(self._custom_mode_description())
        self.range_row.set_subtitle(_("{count} pages").format(count=converted.total_pages))
        self._update_mode()
        self._schedule_preview()

    def _postscript_failed(self, error: BaseException) -> None:
        if self._closed:
            return
        self._converting_postscript = False
        self.preview_status.set_title(_("Could not convert this PostScript job"))
        self.preview_status.set_description(GLib.markup_escape_text(str(error)))
        self.convert_button.set_visible(True)
        self.preview_stack.set_visible_child_name("status")

    def _update_preview_controls(self, page_number: int) -> None:
        self.preview_page_label.set_text(
            _("Page {page} · {position} of {count} selected").format(
                page=page_number,
                position=self._preview_position + 1,
                count=len(self._preview_pages),
            )
        )
        self.previous_button.set_sensitive(self._preview_position > 0)
        self.next_button.set_sensitive(self._preview_position + 1 < len(self._preview_pages))

    def _move_preview(self, delta: int) -> None:
        position = self._preview_position + delta
        if 0 <= position < len(self._preview_pages):
            self._preview_position = position
            if self._preview_timeout is None:
                self._start_preview()

    def _preview_ready(self, path: Path, generation: int, page_number: int) -> None:
        if generation != self._preview_generation:
            return
        self._preview_pending.discard(page_number)
        self._preview_cache[page_number] = path
        if self._preview_pages[self._preview_position] == page_number:
            self._show_preview_page(path)

    def _show_preview_page(self, path: Path) -> None:
        self.preview_picture.set_filename(str(path))
        self.preview_stack.set_visible_child_name("picture")
        next_position = self._preview_position + 1
        if next_position < len(self._preview_pages):
            next_page = self._preview_pages[next_position]
            if next_page not in self._preview_cache:
                self._request_preview_page(next_page)

    def _preview_failed(self, error: BaseException, generation: int, page_number: int) -> None:
        if generation != self._preview_generation:
            return
        self._preview_pending.discard(page_number)
        if self._preview_pages[self._preview_position] != page_number:
            return
        self.preview_status.set_title(_("Could not compose the preview"))
        self.preview_status.set_description(str(error))
        self.preview_stack.set_visible_child_name("status")

    def _print(self, _widget: Gtk.Widget) -> None:
        if not self.print_button.get_sensitive():
            return
        prepared = self.prepared
        copies = int(self.copies_row.get_value())
        printer = self._selected_printer()
        if printer is None:
            show_message(self, _("No printer selected"), _("Choose a printer before continuing."))
            return
        try:
            selection = self._selection()
        except PageRangeError as error:
            show_message(self, _("Invalid page range"), str(error))
            return

        exact = self.exact_row.get_active()
        media = None if exact else self._selected_media()
        scaling = None if exact else self._selected_scaling()
        self.print_button.set_sensitive(False)
        set_button_content(
            self.print_button,
            _("Preparing…"),
            "pycups-document-print-symbolic",
        )
        self.runner.submit(
            lambda: self.service.reprint(
                prepared,
                printer=printer,
                copies=copies,
                selection=selection,
                preserve_original=exact,
                media_keyword=media.keyword if media else None,
                scaling=scaling,
            ),
            self._finished,
            self._failed,
        )

    def _finished(self, result: ReprintResult) -> None:
        self.close()
        self.on_complete(result)

    def _failed(self, error: BaseException) -> None:
        self.print_button.set_sensitive(True)
        set_button_content(
            self.print_button,
            _("Print"),
            "pycups-document-print-symbolic",
        )
        show_message(self, _("Could not reprint this job"), str(error))
