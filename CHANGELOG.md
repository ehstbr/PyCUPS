# Changelog

All notable changes to PyCUPS are documented here.

## 0.1.22 — 2026-12-01

- Enable calendar selection only on dates that contain retained jobs.
- Adapt quick date ranges to the available history.

## 0.1.21 — 2026-12-01

- Filter history by a calendar day, an inclusive date range, or the last 7 or 14 days.

## 0.1.20 — 2026-12-01

- Use app-specific names for bundled symbolic icons.
- Keep reprint format badges fully visible and remove the changing preview subtitle.

## 0.1.18 — 2026-12-01

- Show separate progress messages for PostScript conversion and sheet preview.
- Prefetch the next selected sheet and reuse rendered previews while print options stay the same.

## 0.1.17 — 2026-12-01

- Recover temporary spool copies and previews left by crashed sessions while preserving active sessions.
- Reuse the page count for single-document PDFs and retain unchanged printer filter widgets.

## 0.1.16 — 2026-12-01

- Recycle history rows with GTK ListView and bound reads for file detection and text previews.
- Bundle symbolic SVG fallbacks that follow the GTK foreground color.
- Restart retained PostScript directly or convert a temporary PDF for print options and preview.

## 0.1.15 — 2026-12-01

- Recognize standard PostScript, EPS, and CUPS PostScript spool documents,
  including raw files whose content starts with the PostScript signature.
- Defer every PostScript conversion until its job is selected. With automatic
  conversion disabled by default, the preview area offers an explicit
  **Convert and preview** action.
- Add a persistent **Preview** settings page where automatic conversion can be
  enabled; converted files remain private, temporary, and are removed when
  PyCUPS closes.
- Convert through Ghostscript in noninteractive `SAFER` mode with a bounded
  timeout, private permissions, clear failure messages, and no modification of
  the retained original.
- Preserve **Export original** as the original PS file while using the
  temporary PDF for preview, page navigation, and flexible reprinting.
- Stop selecting and retrieving the first history item automatically at
  startup, so document work begins only after an explicit job selection.
- Skip the expensive destruction and recreation of every GTK history row when
  the 10-second CUPS refresh returns unchanged job metadata, and cache each
  row's normalized search text.
- Add conversion, preferences, packaging, security-flag, export-preservation,
  and refresh-regression tests.

## 0.1.14 — 2026-08-20

- Attach the preview's drag gesture to the stationary scrolled viewport rather
  than to the document widget that moves as the scroll adjustments change.
- Eliminate the widget-relative coordinate feedback loop that could make a
  magnified document shake continuously during mouse panning, including while
  the physical pointer was held still.
- Keep only one queued zoom/rotation center restoration and cancel it as soon
  as manual panning begins, preventing automatic positioning from competing
  with the user's drag.
- Preserve the visual-only zoom and rotation controls in the history viewer;
  the reprint preview and retained source document remain unchanged.
- Add a regression contract that requires the drag controller to remain bound
  to the fixed viewport coordinate space.

## 0.1.13 — 2026-08-20

- Register PyGObject's Cairo foreign-type converter before the main preview's
  drawing callback receives its `cairo.Context`.
- Add `python3-gi-cairo` to the Debian dependencies, source-launcher preflight,
  and English and Brazilian Portuguese installation documentation.
- Treat CUPS job titles, printers, users, and remote update text as literal
  content rather than Pango markup, so ampersands and angle brackets cannot
  cause parsing warnings or alter what is displayed.
- Combine rotation, zoom, fit, actual-size, and PDF page navigation controls
  into one compact horizontal row, reclaiming vertical preview space.
- Retain the 0.1.12 automatic update-window centering correction and extend
  packaging regression coverage for both fixes.

## 0.1.12 — 2026-08-20

- Wait until the newly presented main window is both mapped and active before
  showing an automatic optional-update notice at startup.
- Preserve the main window as the update window's transient parent only after
  the compositor has activated it, allowing reliable parent-relative centering
  instead of calculating a position from incomplete startup geometry.
- Keep manual update checks and standalone mandatory updates unchanged.
- Harden deferred presentation against duplicate callbacks and stale queued
  work, and add coverage for mapped-but-inactive parent windows.

## 0.1.11 — 2026-08-20

- Add a dedicated main-preview toolbar with zoom out, an editable 1–500%
  value, zoom in, fit-to-window, actual 100% size, and visual rotation in both
  directions.
- Let the mouse wheel zoom whenever the pointer is over the main preview;
  preserve the viewport center, expose scrollbars, and support drag-to-pan when
  a magnified page exceeds the available space.
- Keep visual rotation strictly inside the history viewer. The reprint preview
  remains a physically faithful approximation based on destination media,
  printable margins, orientation, and scale.
- Keep **Apply** and **Start using PyCUPS** labels stable while settings are
  saved and CUPS readiness is verified by the existing blocking dialog.
- Add symbolic icons to primary actions and remove unnecessary ellipses from
  **Export original** and **Reprint**.
- Rebuild the English and Brazilian Portuguese GitHub documentation with a
  complete screenshot gallery, practical use cases, privacy and retention
  guidance, translation links, installation paths, and natural search terms.
- Add GitHub Actions CI/package builds, Dependabot, structured bug and feature
  forms, a pull-request checklist, support and security policies, repository
  attributes, editor defaults, and ignore rules.
- Include all documentation and screenshot assets in the reproducible GitHub
  source ZIP and extend tests for preview geometry and packaging contracts.

## 0.1.10 — 2026-08-19

- Show a non-dismissible **Restarting CUPS…** mini dialog after saving
  retention or global server settings, including the onboarding proposal.
- Block every PyCUPS window, shortcut, and application action until the local
  scheduler is confirmed ready; only the progress dialog remains usable.
- Poll fresh IPP connections instead of treating the return of `cupsctl` as a
  readiness signal, require consecutive successful probes, and replace the
  stale pre-restart connection before resuming.
- Pause automatic job-history refresh and ignore an already-running refresh's
  transient connection failure while CUPS is restarting.
- Place the onboarding wait over its final page and enable **Start using
  PyCUPS** only after the connection is confirmed.
- If CUPS remains unavailable after a probe period, keep the app blocked and
  start another probe automatically; **Try again** remains available for an
  immediate attempt and **Close PyCUPS** provides a safe exit.
- Add tests for stable reconnection, timeout safety, shutdown cancellation,
  global UI blocking, and refresh suppression.

## 0.1.9 — 2026-08-19

- Replace the welcome and completion `Adw.StatusPage` heroes with compact GTK
  layouts so neither step creates an isolated internal scrollbar.
- Reduce onboarding margins, spacing, and hero icon size to fit the standard
  760 × 720 window comfortably without removing privacy or setup information.
- Keep a single page-level scrolling region as a fallback for the longer
  retention form and for unusually short resized windows; nested scrolling is
  no longer possible in any of the three steps.
- Add a regression contract covering the responsive hero and single-scroller
  structure.

## 0.1.8 — 2026-08-19

- Add a three-step first-run welcome flow with a privacy and transparency
  introduction, editable CUPS retention proposal, and final confirmation.
- Explain that retained documents and job metadata are never uploaded, the
  only automatic internet request is the GitHub version check, and the full
  source code is public.
- Read and display the computer's live `PreserveJobFiles`,
  `PreserveJobHistory`, and `MaxJobs` values before offering a change.
- Prefill an editable balance of 30-day retained files, 90-day history, and
  unlimited job count (`MaxJobs=0`). Finite time limits still prevent
  indefinite document and metadata retention.
- Require **Apply and continue** plus PolicyKit authorization before changing
  CUPS, or allow **Skip without changes** to preserve the configuration.
- Save only a local first-run completion flag under the user's configuration
  directory; no retention value or print information is stored there.
- Add **Welcome and initial setup** to the main menu so the flow can be opened
  again at any time.
- Keep mandatory updates ahead of onboarding and defer optional notices until
  the welcome flow is complete, avoiding competing startup windows.
- Add tests for the suggested profile, state-file handling, explicit-only
  application, three-page structure, and menu integration.

## 0.1.7 — 2026-08-19

- Standardize **PyCUPS** as the application name in the title bar, launcher,
  Settings, About, update messages, package metadata, and documentation.
- Retain **CUPS Archive** as the product description without restoring a
  subtitle to the main title bar.
- Distinguish the application from the system's PyCUPS Python bindings in
  credits and technical documentation.
- Keep the existing application ID, command, Debian package name, preferences,
  and update endpoint so upgrades remain compatible.

## 0.1.6 — 2026-08-19

- Move **Apply** into a fixed footer on the Retention and Server tabs so it
  remains available while their forms scroll.
- Remove the redundant loaded-configuration cards and keep concise loading or
  error feedback in the fixed footer.
- Put the reprint preview on the left and keep the options in a stable right
  pane.
- Add **No time limit for retained files**, mapped explicitly to
  `PreserveJobFiles=Yes`; installation and startup remain non-mutating.
- Namespace retrieved spool copies by job ID, preventing a newly opened job
  from overwriting the cached document of another job.
- Fix page-two preview failures and the related risk of exporting or
  reprinting the wrong cached spool copy.
- Add regression tests for fixed actions, pane order, unlimited file
  retention, and per-job spool isolation.

## 0.1.5 — 2026-08-19

- Keep the **Target paper** selector at a stable visual width so unusually
  long CUPS media names cannot compress the row title and subtitle.
- Ellipsize only the selected value while retaining complete names in the
  popup list.
- Expose the complete selected paper name through a tooltip.
- Add regression coverage for the bounded selector layout contract.

## 0.1.4 — 2026-08-19

- Fix the blank history pane shown at startup while a selected job preview was
  already visible.
- Populate the all/multiple-printer checklist before GTK evaluates each new job
  row, avoiding an initial internal state with no selected printers.
- Explicitly invalidate the `Gtk.ListBox` filter after rebuilding history so
  cached visibility cannot survive a printer-selection update.
- Preserve synchronization between the visible row and the selected job preview.

## 0.1.3 — 2026-08-19

- Replace the single-printer history selector with a checklist supporting all
  printers or any selected combination.
- Refresh the live CUPS job list every 10 seconds so newly printed and active
  jobs appear automatically.
- Read destination media, printable margins, model, defaults, and scaling
  capabilities through IPP printer attributes.
- Add a two-pane reprint dialog with exact-restart mode, destination paper and
  `print-scaling` choices, selected-page navigation, and a composed PDF
  target-sheet preview.
- Send the selected `media`, `print-scaling`, and copy count to CUPS for new
  flexible reprint jobs while preserving exact restart behavior separately.
- Add the PyNextCloud Sync update workflow: bounded and validated SemVer
  manifest, startup/manual checks, fail-open network errors, optional notices,
  blocking mandatory notices, mapped-window presentation, and GitHub release
  links.
- Expand About with release notes, GitHub, issue, changelog, license, credits,
  and diagnostic information.
- Split Settings into Retention, Server, and Maintenance pages and add only
  bounded global CUPS switches—never per-printer management.
- Extend the PolicyKit helper with explicit retention/server modes and strict
  values while keeping package installation and startup non-mutating.
- Add regression tests for printer selection, IPP capability normalization,
  PDF target-sheet composition, flexible CUPS options, global settings, and
  version-manifest validation.

## 0.1.2 — 2026-08-19

- Add a main-window printer selector with **All printers** and one entry for
  every printer found in the CUPS history.
- Register the PyCUPS password callback in the worker thread and show a native
  username/password prompt only after CUPS requests authentication.
- Clear the password field after every prompt and never persist CUPS
  credentials.
- Attempt `CUPS-Get-Document` for every eligible job, including jobs whose
  `job-preserved` attribute is false.
- Allow exact restart attempts for completed, canceled, and aborted jobs, then
  show the actual CUPS result instead of disabling the action from metadata.
- Distinguish authentication cancellation, authorization denial, missing spool
  files, and other CUPS retrieval failures.
- Fix discovery of `/usr/share/locale` so the installed package follows the
  desktop's Brazilian Portuguese locale.
- Serialize operations on the shared PyCUPS connection and add authentication
  regression tests.

## 0.1.1 — 2026-08-19

- Make explicit that installing or opening PyCUPS never changes CUPS.
- Disable retention controls until the current live CUPS values are loaded.
- Populate the editor from the computer's configuration instead of a 90-day,
  unlimited-history, and unlimited-`MaxJobs` preset.
- Remove the suggested-profile shortcut from the settings screen.
- Keep every supported value, including 90 days and `MaxJobs=0`, available for
  manual selection followed by an explicit **Apply** action.
- Add a regression test that rejects retention commands in Debian installation
  and removal scripts.

## 0.1.0 — 2026-08-19

- Add a native GTK 4 and Libadwaita history browser for local CUPS jobs.
- Search by title, user, printer, state, or job number and filter by state.
- Retrieve preserved documents through PyCUPS `getDocument`.
- Preview PDF files page by page, plus common image and text documents.
- Export a retained source document.
- Restart an exact original job through CUPS.
- Extract and reprint selected PDF pages, including ranges such as
  `1,4,7-10`, as a new job.
- Support PDF-only multi-document jobs by combining them in document order.
- Choose the destination printer and copy count for flexible reprints.
- Purge individual jobs or the complete visible history after confirmation.
- Configure 90-day file retention, time-unlimited history, and unlimited
  `MaxJobs` through a bounded PolicyKit helper.
- Document the CUPS defaults and the difference between history metadata and
  retained reprintable files.
- Add Brazilian Portuguese localization, Debian packaging, and unit tests.
