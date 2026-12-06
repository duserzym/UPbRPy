"""Nonmodal standards notices, persistent update badge and adoption UI."""
from html import escape
from pathlib import Path
import weakref
import copy
import math
from decimal import Decimal, ROUND_HALF_UP
from shiboken6 import isValid

from PySide6 import QtCore, QtGui, QtWidgets

from GUI.theme import active_theme
from GUI.standards_refresh import (
    LibraryStore, NeedsNewerStudio, affected_standards, compare_libraries, standard_names,
)
from GUI.standards_updates import StandardsCheck

_CONTROLLERS = weakref.WeakSet()

# Presentation only: comparison records and exact values retain stored tokens.
_UNCERTAINTY_LABELS = {
    "": "type unspecified",
    "1sd": "1σ",
    "1sd_abs": "1σ (absolute)",
    "2sd": "2σ",
    "2s": "2σ",
    "expanded_95": "95% conf.",
    "reported_unspecified": "reported, type unspecified",
}


def _controllers():
    return tuple(c for c in _CONTROLLERS if isValid(c) and isValid(c.view) and not c._closing)


def _plain(value):
    if value is None or value == "":
        return "not available"
    if isinstance(value, dict):
        # Source registry records are presented as citations, never Python repr.
        if "display" in value:
            return "; ".join(str(value[k]) for k in ("display", "doi", "notes", "no_doi_reason") if value.get(k))
        return "; ".join(f"{k}: {_plain(v)}" for k, v in value.items())
    if isinstance(value, (list, tuple)):
        return ", ".join(map(str, value)) or "none"
    return str(value)


def _text(value, *, exact=False):
    """Display two significant uncertainty digits, or six value digits."""
    if value is None:
        return "not available"
    if not isinstance(value, dict):
        return _plain(value)
    number, uncertainty = value.get("value"), value.get("uncertainty")
    numeric = isinstance(number, (int, float)) and not isinstance(number, bool)
    has_uncertainty = isinstance(uncertainty, (int, float)) and math.isfinite(uncertainty) and uncertainty > 0
    if numeric and not exact and has_uncertainty:
        u = Decimal(str(uncertainty))
        quantum = Decimal(1).scaleb(u.adjusted() - 1)
        u = u.quantize(quantum, rounding=ROUND_HALF_UP)
        quantum = Decimal(1).scaleb(u.adjusted() - 1)
        u = u.quantize(quantum, rounding=ROUND_HALF_UP)
        n = Decimal(str(number)).quantize(quantum, rounding=ROUND_HALF_UP)
        result = f"{n:f} ± {u:f}"
    else:
        result = repr(number) if exact and numeric else (f"{number:.6g}" if numeric else _plain(number))
        if uncertainty not in (None, ""):
            result += " ± " + (repr(uncertainty) if exact else f"{uncertainty:.2g}")
    if uncertainty not in (None, ""):
        kind = value.get("uncertainty_type") or ""
        label = (kind or "type unspecified") if exact else _UNCERTAINTY_LABELS.get(kind, kind)
        result += f" ({label})"
    if value.get("unit") and value["unit"] != "ratio":
        result += " " + value["unit"]
    return result


def _delta(change):
    a, b = (v.get("value") if v else None for v in (change.before, change.after))
    if isinstance(a, (float, int)) and isinstance(b, (float, int)) and a and b:
        return f"{(b / a - 1) * 100:+.3g}%"
    return "—"


def _entry_order(entry):
    return ({"critical": 0, "recommended": 1, "documentation": 2}[entry["importance"]],
            -int(entry["date"].replace("-", "")), entry["id"])


def summary_html(difference, roles=None, *, mode="summary"):
    """Render compact per-standard tables; notes and exact values are separate."""
    roles = roles or {}
    if difference is None:
        return "<p>Studio cannot interpret this library yet. Your active library and results are unchanged.</p>"
    theme = active_theme()
    result = [f"<style>td,th {{padding:5px;}} th {{text-align:left;}} h3 {{color:{theme.text};}} a {{color:{theme.accent};}}</style>"]
    def label(name):
        tag = f" <span style='color:{theme.accent}'> · {escape(roles[name])} · open session</span>" if name in roles else ""
        return escape(name) + tag
    def table(standard):
        changes = [c for c in difference.changes if c.standard == standard]
        if mode == "details":
            details = set()
            for c in changes:
                for field in sorted((set(c.before or {}) | set(c.after or {})) - set(("value", "uncertainty", "uncertainty_type", "unit", "standard", "quantity", "material", "aliases", "role"))):
                    a, b = (c.before or {}).get(field), (c.after or {}).get(field)
                    if a != b:
                        details.add((field, _plain(a), _plain(b)))
                if c.quantity == "sources":
                    details.add(("Sources", _plain((c.before or {}).get("value")), _plain((c.after or {}).get("value"))))
                elif not isinstance((c.after or c.before or {}).get("value"), (float, int)):
                    details.add((c.quantity, _plain((c.before or {}).get("value")), _plain((c.after or {}).get("value"))))
            for field, a, b in sorted(details):
                result.append(f"<p><b>{escape(field.replace('_', ' ').capitalize())}</b><br>Before: {escape(a)}<br>After: {escape(b)}</p>")
            for entry in difference.reasons:
                if standard in entry["standards"] and entry.get("detail"):
                    result.append(f"<p>{escape(entry['detail'])}</p>")
            return
        result.append("<table width='98%' cellspacing='0'><tr><th>Quantity</th><th>Before</th><th>After</th><th>Δ</th></tr>")
        for c in changes:
            a, b = (v.get("value") if v else None for v in (c.before, c.after))
            # Numeric rows and calibration metadata belong beside the reason.
            if mode == "summary" and not (c.calibration or isinstance(a, (int, float)) or isinstance(b, (int, float))):
                continue
            if c.quantity == "sources":
                continue
            quantity = c.quantity.replace("unavailable_ratios", "Unavailable ratios").replace("_age", " age")
            if c.derived:
                quantity += " (derived)"
            result.append(f"<tr><td>{escape(quantity)}</td><td>{escape(_text(c.before, exact=mode == 'exact'))}</td>"
                          f"<td>{escape(_text(c.after, exact=mode == 'exact'))}</td><td>{escape(_delta(c))}</td></tr>")
        result.append("</table>")
        if mode == "summary":
            result.append(f"<p><a href='details:{escape(standard, quote=True)}'>Notes &amp; citations…</a> · <a href='exact:{escape(standard, quote=True)}'>Exact values…</a></p>")
    standards = {c.standard for c in difference.changes} | set(difference.added + difference.removed)
    if mode != "summary":
        for standard in sorted(standards, key=lambda s: (s not in roles, s.casefold())):
            result.append(f"<h3>{label(standard)}</h3>"); table(standard)
        return "".join(result)
    shown = set()
    for entry in sorted(difference.reasons, key=_entry_order):
        names = standards.intersection(entry["standards"])
        if not names:
            continue
        color = {"critical": "#9a3412", "recommended": theme.accent, "documentation": theme.muted}[entry["importance"]]
        result.append(f"<p><span style='color:{color};background-color:{theme.surface_soft};'><b>{escape(entry['importance'].capitalize())}</b></span> · {escape(entry['date'])}</p>"
                      f"<h3>{escape(entry['title'])}</h3><p>{escape(entry.get('reason', entry.get('why', '')))}</p>")
        for standard in sorted(names, key=lambda s: (s not in roles, s.casefold())):
            if standard in shown:
                continue
            tag = " · added" if standard in difference.added else (" · removed" if standard in difference.removed else "")
            result.append(f"<h3>{label(standard)}{tag}</h3>"); table(standard); shown.add(standard)
        result.append("<hr>")
    for standard in sorted(standards - shown, key=lambda s: (s not in difference.calibration_standards, s not in roles, s.casefold())):
        group = "Calibration targets" if standard in difference.calibration_standards else "Documentation only"
        tag = " · added" if standard in difference.added else (" · removed" if standard in difference.removed else "")
        result.append(f"<h3>{label(standard)}{tag}</h3><p>{group} changed.</p>"); table(standard); result.append("<hr>")
    return "".join(result)


def _style(dialog):
    theme = active_theme()
    dialog.setStyleSheet(f"QDialog {{background:{theme.window};color:{theme.text};}} "
        f"QTextBrowser {{background:{theme.input_bg};color:{theme.text};border:1px solid {theme.input_border};border-radius:6px;padding:10px;}} "
        f"QPushButton:default {{background:{theme.accent};color:white;padding:8px 18px;border-radius:6px;}}")


class StandardsNotice(QtWidgets.QDialog):
    """Review target changes with expandable notes and full-precision values."""
    updateRequested = QtCore.Signal()
    appUpdateRequested = QtCore.Signal()

    def __init__(self, check, roles=None, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Standards update")
        self.setObjectName("StandardsNotice")
        self.setModal(False)
        self.resize(940, 670)
        layout = QtWidgets.QVBoxLayout(self); layout.setContentsMargins(24, 20, 24, 20)
        diff = check.difference
        calibration = bool(diff and diff.calibration_standards)
        self.heading = QtWidgets.QLabel("Review reference standards" if calibration else "Reference library update")
        font = self.heading.font(); font.setPointSize(20); font.setBold(True); self.heading.setFont(font)
        layout.addWidget(self.heading)
        critical = calibration and any(e["importance"] == "critical" for e in diff.reasons)
        intro = ("Critical corrections: calibration targets have changed. Update before your next reduction." if critical else
                 "Calibration targets have changed. Review the updates before your next reduction." if calibration else
                 "Reference citations and notes were updated. No calibration targets or numeric values changed.")
        self.original_intro = check.compatibility or check.validation_error or intro
        self.intro = QtWidgets.QLabel(self.original_intro); self.intro.setTextFormat(QtCore.Qt.TextFormat.PlainText); self.intro.setWordWrap(True)
        layout.addWidget(self.intro)
        reassurance = QtWidgets.QLabel("Existing results stay unchanged until you choose to recompute."); layout.addWidget(reassurance)
        self.summary = QtWidgets.QLabel(); self.summary.setWordWrap(True)
        if diff:
            names = {c.standard for c in diff.changes} | set(diff.added + diff.removed)
            docs = names - diff.calibration_standards
            impact = ", ".join(f"{s} ({roles[s]})" for s in sorted((roles or {}).keys() & diff.calibration_standards))
            self.summary.setText(f"{len(diff.calibration_standards)} standards changed calibration targets · {len(docs)} documentation only · {len(diff.added)} added, {len(diff.removed)} removed\\n".replace('\\n', '\n') +
                                 (f"Affects open sessions: {impact}" if impact else "None of your open sessions use a changed calibration target."))
        else:
            self.summary.setText("Update available · Changes cannot be fully reviewed with this Studio version.")
        layout.addWidget(self.summary)
        self.tabs = QtWidgets.QTabWidget()
        self.browsers = []
        for mode, title in (("summary", "Summary && target changes"), ("details", "Notes && citations"), ("exact", "Exact values")):
            browser = QtWidgets.QTextBrowser(); browser.setOpenExternalLinks(False); browser.setOpenLinks(False)
            browser.setHtml(summary_html(diff, roles, mode=mode)); browser.anchorClicked.connect(self._expand)
            self.tabs.addTab(browser, title); self.browsers.append(browser)
        self.browser = self.browsers[0]; layout.addWidget(self.tabs, 1)
        date = check.revision_date[:10]
        if not date and check.snapshot_path:
            import tomllib
            try:
                date = tomllib.loads((Path(check.snapshot_path) / "UPSTREAM.toml").read_text()).get("commit_date", "")[:10]
            except (OSError, ValueError):
                pass
        self.revision = QtWidgets.QLabel(f"Library revision {check.revision[:12]}" + (f" ({date})" if date else "")); layout.addWidget(self.revision)
        footer = QtWidgets.QLabel("Choosing Later keeps your current standards. Reopen this notice from Standards update in the bottom-right status bar or Help › Check for updates.")
        footer.setWordWrap(True); layout.addWidget(footer)
        row = QtWidgets.QHBoxLayout(); row.addStretch()
        self.later = QtWidgets.QPushButton("Later"); self.later.setAutoDefault(False); self.later.clicked.connect(self.close); row.addWidget(self.later)
        self.update_button = QtWidgets.QPushButton("Check for app updates" if check.compatibility else "Check again" if check.validation_error else "Update standards")
        self.update_button.setDefault(True)
        self.update_button.clicked.connect(self.appUpdateRequested if check.compatibility else self.updateRequested)
        row.addWidget(self.update_button); layout.addLayout(row)
        _style(self)

    def _expand(self, url):
        index = 1 if url.scheme() == "details" else 2
        self.tabs.setCurrentIndex(index)
        browser = self.browsers[index]
        cursor = browser.document().find(url.path())
        if not cursor.isNull():
            browser.setTextCursor(cursor)
            browser.ensureCursorVisible()


class _MessageLabel(QtWidgets.QLabel):
    def toPlainText(self):
        return self.text()


class StandardsMessage(QtWidgets.QDialog):
    """Content-sized, themed success, compatibility and failure messages."""
    def __init__(self, title, message, *, action=None, callback=None, dismiss=None, parent=None):
        super().__init__(parent)
        self.setWindowTitle(title); self.setMinimumWidth(520); self.setMaximumHeight(480)
        layout = QtWidgets.QVBoxLayout(self); layout.setContentsMargins(24, 20, 24, 20); layout.setSpacing(16)
        heading = QtWidgets.QLabel(title); heading.setWordWrap(True)
        font = heading.font(); font.setPointSize(18); font.setBold(True); heading.setFont(font); heading.setSizePolicy(QtWidgets.QSizePolicy.Preferred, QtWidgets.QSizePolicy.Fixed); layout.addWidget(heading)
        if message.count('•') > 4:
            self.body = QtWidgets.QTextBrowser(); self.body.setPlainText(message); self.body.setMaximumHeight(280)
        else:
            self.body = _MessageLabel(message); self.body.setWordWrap(True); self.body.setTextFormat(QtCore.Qt.TextFormat.PlainText)
            self.body.setAlignment(QtCore.Qt.AlignLeft | QtCore.Qt.AlignTop)
            self.body.setSizePolicy(QtWidgets.QSizePolicy.Preferred, QtWidgets.QSizePolicy.Fixed)
            self.body.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.body)
        row = QtWidgets.QHBoxLayout(); row.addStretch()
        close = QtWidgets.QPushButton(dismiss or ("Later" if action else "Close")); close.setAutoDefault(False); close.clicked.connect(self.close); row.addWidget(close)
        if action:
            self.action = QtWidgets.QPushButton(action); self.action.setDefault(True)
            self.action.clicked.connect(callback); row.addWidget(self.action)
        layout.addLayout(row); _style(self)
        if isinstance(self.body, _MessageLabel):
            self.body.setFixedHeight(self.body.heightForWidth(592))
        self.resize(640, self.sizeHint().height())


class _AdoptWorker(QtCore.QThread):
    result = QtCore.Signal(object)
    def __init__(self, store, snapshot, active, version, custom, rollback, parent, contexts=()):
        super().__init__(parent)
        self.args = store, snapshot, active, version, custom, rollback
        self.contexts = contexts

    def run(self):
        store, snapshot, active, version, custom, rollback = self.args
        try:
            impacts, comparisons = {}, {}
            difference = None
            def review(target, archive):
                nonlocal difference
                difference = compare_libraries(active, target)
                for token, session in self.contexts:
                    pipeline = session.pipeline
                    recorded_path = getattr(pipeline, "reference_library_path", None)
                    recorded = pipeline.reference_library_identity()
                    # Include uncertainties across previously skipped updates.
                    specific = difference
                    if recorded_path:
                        key = (str(recorded_path), recorded.get("sha256"))
                        try:
                            if key not in comparisons:
                                comparisons[key] = compare_libraries(recorded_path, target)
                            specific = comparisons[key]
                        except (OSError, ValueError):
                            pass  # archived targets still permit numeric comparison
                    impacts[token] = affected_standards(session, specific, archive)
                # LibraryStore calls this before atomic publication. A close
                # during validation leaves the selection and library intact.
                if self.isInterruptionRequested():
                    raise InterruptedError("Standards adoption cancelled before publication.")
            path, archive = (store.rollback(version=version, custom_path=custom, before_publish=review) if rollback else
                store.activate(snapshot, active, version=version, custom_path=custom,
                               allow_custom=True, before_publish=review))
            self.result.emit((path, archive, difference, impacts))
        except Exception as exc:
            self.result.emit(exc)


class StandardsController(QtCore.QObject):
    """One view per reduction tab, with app-wide adoption and notice ownership."""
    def __init__(self, updater, window):
        super().__init__(window)
        self.updater, self.view = updater, window
        self.dialog = self.message = self.job = None
        self._review_prompt = None
        self._closing = False
        self.store = LibraryStore()
        _CONTROLLERS.add(self)
        window.installEventFilter(self)
        updater.standardsNotice.connect(self._auto_notice)
        updater.standardsChanged.connect(self._badge)
        QtWidgets.QApplication.instance().aboutToQuit.connect(self.shutdown)
        self._badge()

    def _badge(self):
        if self._closing or self.updater._closing:
            return
        self.view.check_updates_button._changed(self.updater.state)
        pending = self.updater.standards.warning and bool(self.updater.standards.snapshot_path or self.updater.standards.validation_error)
        if hasattr(self.view, "standards_update_chip"):
            self.view.standards_update_chip.setVisible(pending)
            critical = bool(self.updater.standards.difference and any(e["importance"] == "critical" for e in self.updater.standards.difference.reasons))
            theme = active_theme()
            self.view.standards_update_chip.setStyleSheet(f"QPushButton {{color:{theme.text};background:{theme.accent_soft};border:0;border-radius:8px;padding:3px 9px;}}")
            self.view.standards_update_chip.setText("Standards update" if not critical else "Standards corrections")
            dot = QtGui.QPixmap(12, 12); dot.fill(QtCore.Qt.GlobalColor.transparent)
            painter = QtGui.QPainter(dot); painter.setRenderHint(QtGui.QPainter.Antialiasing)
            painter.setPen(QtCore.Qt.PenStyle.NoPen); painter.setBrush(QtGui.QColor("#d97706" if critical else theme.accent))
            painter.drawEllipse(QtCore.QPointF(6, 6), 4, 4); painter.end()
            self.view.standards_update_chip.setIcon(QtGui.QIcon(dot))
            self.view.standards_update_chip.setIconSize(QtCore.QSize(12, 12))

    def eventFilter(self, watched, event):
        if event.type() in (QtCore.QEvent.Type.Show, QtCore.QEvent.Type.WindowActivate):
            QtCore.QTimer.singleShot(0, self._auto_notice)
        return super().eventFilter(watched, event)

    def _auto_notice(self):
        if self._closing or self.updater._closing:
            return
        if not (self.updater.standards.warning and (self.updater.standards.snapshot_path or self.updater.standards.validation_error)):
            return
        if not self.view.isVisible():
            return
        root = self.view.window()
        if hasattr(root, "tabs") and root.tabs.currentWidget() is not self.view:
            return
        app = QtWidgets.QApplication.instance()
        seen = getattr(app, "_standards_noticed", set())
        revision = self.updater.standards.revision
        if revision in seen:
            return
        app._standards_noticed = seen | {revision}
        check = self.updater.standards
        if check.compatibility or check.validation_error or (check.difference and not check.difference.calibration_standards):
            key = "standards/attention_revision" if check.compatibility or check.validation_error else "standards/documentation_noticed_revision"
            if self.updater.prefs.value(key, "", type=str) == revision:
                return
            self.updater.prefs.setValue(key, revision)
            if not (check.compatibility or check.validation_error):
                self._message("Reference notes updated", "Reference citations and notes were updated. No calibration targets or numeric values changed. Your existing results are unchanged.\n\nReview them anytime from Standards update in the status bar.",
                              action="Review notes", callback=lambda: (self.message.close(), self.show_notice()))
                return
        self.show_notice()

    def show_notice(self):
        check = self.updater.standards
        if check.compatibility:
            self._message("Newer Studio version required", check.compatibility + "\n\nYour active library and existing results are unchanged.",
                          action="Check for app updates", callback=self._app_update)
            return
        if check.validation_error:
            title = "Lab overlay needs attention" if "lab overlay" in check.validation_error else "Standards update needs attention"
            self._message(title, check.validation_error + "\n\nYour active library and existing results are unchanged.",
                          action="Check again", callback=self._retry, dismiss="Close")
            return
        if not check.snapshot_path:
            self.updater.check_standards()
            return
        if self.dialog is not None:
            self.dialog.close()
        roles = {}
        for controller in _controllers():
            for name, role in standard_names(controller.view.session).items():
                roles[name] = ", ".join(dict.fromkeys([*roles.get(name, "").split(", "), *role.split(", ")])).strip(", ")
        # Resolve each session against its own archive, including removed aliases.
        from GUI.services import session_standard_archive
        priority = {"primary U/Pb": 0, "primary Pb/Pb": 1, "primary Th/Pb": 2, "concentration": 3, "secondary": 4}
        for controller in _controllers():
            archive = session_standard_archive(controller.view.session)
            for canonical, names in archive.attrs.get("standard_aliases", {}).items():
                values = [r for name in (canonical, *names) for r in roles.get(name, "").split(", ") if r]
                if values:
                    values += roles.get(canonical, "").split(", ") if canonical in roles else []
                    roles[canonical] = ", ".join(sorted(set(values), key=lambda r: priority.get(r, 5)))
        roles = {name: ", ".join(sorted(set(value.split(", ")), key=lambda r: priority.get(r, 5))) for name, value in roles.items()}
        self.dialog = StandardsNotice(check, roles, self.view.window())
        self.dialog.updateRequested.connect(self.adopt)
        self.dialog.appUpdateRequested.connect(self._app_update)
        self.dialog.show()
        self.dialog.raise_()

    def review_sessions(self):
        if self._review_prompt is not None and isValid(self._review_prompt):
            self._review_prompt.show()
            self._review_prompt.raise_()

    def _app_update(self):
        if self.dialog:
            self.dialog.close()
        self.view.version_chip.open_dialog(manual=True)

    def _retry(self):
        if self.message:
            self.message.close()
        self.updater.check_standards(manual=True)

    def _message(self, title, body, **kwargs):
        self.message = StandardsMessage(title, body, parent=self.view.window(), **kwargs)
        self.message.show()
        return self.message

    def adopt(self, *, rollback=False, custom_confirmed=False):
        if self._closing or self.updater._closing or self.job or any(c.job is not None for c in _controllers()):
            return
        from GUI.services import current_standard_archive_path, default_reference_material_library_path
        if any(c.view._active_worker is not None for c in _controllers()):
            self._message("Finish the current reduction", "Update standards after the current calculation finishes. Your results and library are unchanged.")
            return
        custom = self.view.settings.value("reference_library_path", "", type=str)
        if custom and (Path(custom).resolve() == Path(default_reference_material_library_path()).resolve() or self.store.is_managed(custom)):
            custom = ""
        if custom and not rollback and not custom_confirmed:
            self._message("Switch to the public standards library?", f"Studio is currently using your custom library:\n{custom}\n\nSwitching activates the downloaded public library while keeping your custom file and lab overlay untouched. Roll back standards returns to your live custom library; you can also use the library chooser.",
                dismiss="Keep custom library", action="Use public library", callback=lambda: (self.message.close(), self.adopt(custom_confirmed=True)))
            return
        contexts = []
        for controller in _controllers():
            session = controller.view.session
            if session.pipeline is not None:
                snapshot = copy.copy(session)
                snapshot.pipeline = copy.copy(session.pipeline)
                snapshot.pipeline.config = copy.deepcopy(session.pipeline.config)
                contexts.append((id(session), snapshot))
        self.job = _AdoptWorker(self.store, self.updater.standards.snapshot_path,
            current_standard_archive_path(), self.updater.version, custom, rollback, self.updater, contexts)
        self.job.result.connect(self._adopted)
        self.job.finished.connect(self._finished)
        if self.dialog:
            self.dialog.update_button.setEnabled(False)
            self.dialog.intro.setText("Validating the library and your lab overlay…")
        self.updater._start_standards_worker(self.job)

    def _finished(self):
        if self.sender() is self.job:
            self.job = None
        if not self._closing and not self.updater._closing and self.dialog and isValid(self.dialog):
            self.dialog.update_button.setEnabled(True)
            self.dialog.intro.setText(self.dialog.original_intro)

    @QtCore.Slot()
    def shutdown(self):
        """Join adoption before closing a tab, without opening completion UI."""
        self._closing = True
        for dialog in (self.dialog, self.message, self._review_prompt):
            if dialog is not None and isValid(dialog):
                dialog.close()
        if self.job is not None and isValid(self.job):
            if self.job.isRunning():
                self.job.requestInterruption()
            self.job.wait()
        QtCore.QCoreApplication.sendPostedEvents(self, QtCore.QEvent.Type.MetaCall)

    def _adopted(self, result):
        if self.updater._closing:
            return
        if isinstance(result, Exception):
            if self._closing:
                return
            newer = isinstance(result, NeedsNewerStudio)
            if newer:
                self._message("Newer Studio version required", str(result) + "\n\nYour active library and existing results are unchanged.",
                              action="Check for app updates", callback=self._app_update)
            else:
                detail = str(result)
                body = ("A downloaded reference file did not pass integrity verification, likely due to an incomplete download or modified local cache."
                        if "checksum" in detail or "incomplete" in detail else "Studio could not apply this reference-library update.")
                if "lab overlay" in detail:
                    body = detail
                else:
                    body += "\n\nTechnical detail: " + detail.replace("Standards snapshot checksum failed:", "checksum mismatch for")
                self._message("Standards update failed", body + "\n\nYour active library and existing results are unchanged. Click Check again to download and validate a fresh copy.",
                              dismiss="Close", action="Check again", callback=self._retry)
            return
        path, archive, difference, *extra = result
        impacts = extra[0] if extra else {}
        from GUI.services import activate_validated_standard_archive
        affected = []
        for controller in _controllers():
            session = controller.view.session
            # Sessions opened during validation are also pinned before the
            # shared active selection changes.
            if session.pipeline is not None:
                session.pipeline._standards_refresh_pinned = True
            names = impacts.get(id(session))
            if names is None:
                names = affected_standards(session, difference, archive)
            if names:
                identity = session.pipeline.reference_library_identity()
                affected.append((controller, names, identity.get("sha256") or "unknown provenance", session))
        activate_validated_standard_archive(path, archive)
        updaters = {self.updater}
        for controller in _controllers():
            controller.view.reference_library_path = str(path)
            controller.view._update_reference_library_labels()
            updaters.add(controller.updater)
        for updater in updaters:
            updater.prefs.remove("standards/pending_snapshot")
            updater.prefs.remove("standards/pending_revision")
            updater.standards = StandardsCheck("Standards updated. Existing results retained.")
            updater.standardsChanged.emit()
        if self._closing:
            return
        if self.dialog:
            self.dialog.close()
        lines = ["The active reference library is now updated. Existing results have not been changed."]
        if affected:
            lines.append("Open sessions using changed calibration targets:")
            for controller, names, digest, _ in affected:
                title = Path(controller.view.session.directory or "Untitled session").name
                lines.append(f"• {title} — {', '.join(names)} (recorded library {digest[:12]})")
            lines.append("Recomputing recalculates calibration and final review for these sessions using the updated standards. Your spot selections, reviewed baseline windows, and saved project files on disk are not modified.")
            if any(c.view.session.pipeline is not None and all(c is not a[0] for a in affected) for c in _controllers()):
                lines.append("Unaffected open sessions stay on their recorded library.")
        else:
            lines.append("No open session uses a changed calibration target. Open sessions stay on their recorded library.")
        def recompute():
            still_open = [(c, session) for c, _, _, session in affected
                          if isValid(c.view) and c.view.session is session]
            busy = [c for c, _ in still_open if c.view._active_worker is not None]
            if busy:
                self._message("Finish the current reduction", "Wait for the current calculation, then review the standards update again.")
                return
            self._review_prompt.close()
            for controller, _ in still_open:
                pipeline = controller.view.session.pipeline
                pipeline.standard_archive = archive
                pipeline.reference_library_path = path
                pipeline._standards_refresh_pinned = True
                controller.view._clear_reduction_cache()
                controller.view.run_final_review()
        self._review_prompt = self._message("Standards updated · review open sessions", "\n\n".join(lines),
            dismiss="Keep current results",
            **({"action": "Recompute affected sessions", "callback": recompute} if affected else {}))
        if affected:
            self._review_prompt.body.setToolTip("\n".join(f"{Path(c.view.session.directory or 'Untitled session').name}: {digest}" for c, _, digest, _ in affected))
        self.updater.standardsChanged.emit()

