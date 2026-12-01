"""A read-only Studio compilation window, backed by stored database results."""
import numpy as np
import pandas as pd
import pyqtgraph as pg
from PySide6 import QtCore, QtGui, QtWidgets
from shiboken6 import isValid

from GUI.compilation import AGES, PALETTE, basis_warnings, export_csv, level_frame, recorded
from GUI.compilation_http import CompilationReader
from GUI.theme import active_theme
from GUI.widgets import ConcordiaReviewWidget, DataFrameTableModel
from UPbRPy.integration import upbdb as db
from UPbRPy.results import weighted_mean_and_mswd, format_value_with_uncertainty, format_mswd
from UPbRPy.regression import fit_discordia, fit_record


class CompilationConcordia(ConcordiaReviewWidget):
    """Reuse the native concordia geometry with dataset styles and provenance."""

    def __init__(self):
        super().__init__()
        self.datasets = {}
        self.row_lookup = {}

    def _update_selection_style(self, *, positions_changed=False):
        super()._update_selection_style(positions_changed=positions_changed)
        if self._scatter is None:
            return
        self._scatter.setSymbol([self.datasets[self.row_lookup[p[0]]['dataset_key']].marker for p in self._points])
        for name, ellipse, _color in self._ellipses:
            dataset = self.datasets[self.row_lookup[name]['dataset_key']]
            pen = QtGui.QPen(ellipse.opts['pen'])
            dash = dataset.ref.get('style', {}).get('dash')
            if dash:
                try:
                    pattern = [float(value) for value in dash.split()]
                    if len(pattern) % 2 == 0 and pattern and all(np.isfinite(v) and v > 0 for v in pattern):
                        pen.setDashPattern(pattern)
                    else:
                        pen.setStyle(QtCore.Qt.PenStyle.DashLine)
                except ValueError:
                    pen.setStyle(QtCore.Qt.PenStyle.DashLine)
            pen.setWidthF(2 if dataset.ref['kind'].startswith('tims') else 1)
            ellipse.setPen(pen)
        if self._ellipse_batch:
            self._ellipse_batch.rebuild()

    def tooltip_text(self, index):
        row = self._point_rows[index]
        return '\n'.join(f'{label}: {recorded(row.get(key))}' for label, key in (
            ('Dataset', 'dataset'), ('Source session/run', 'source_name'), ('Analysis', 'analysis'),
            ('Method', 'method'), ('Sample', 'sample'), ('Date', 'analysis_date'), ('Instrument', 'instrument'))) + '\n' + super().tooltip_text(index)


class CompilationView(QtWidgets.QDialog):
    """Load each first page on workers, then request further pages on demand."""

    def __init__(self, links, server, identifier):
        super().__init__(links.parent_widget())
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setWindowTitle('Compilation · Studio')
        self.resize(1160, 720)
        self.setMinimumSize(760, 520)
        self.links, self.identifier = links, identifier
        self.reader = CompilationReader(server)
        self.generation = 0
        self.loading = False
        self.detail = {}
        layout = QtWidgets.QVBoxLayout(self)
        self.status = QtWidgets.QLabel('Loading stored compilation…')
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        controls = QtWidgets.QHBoxLayout()
        self.diagram = QtWidgets.QComboBox()
        self.diagram.addItems(['Wetherill', 'Tera-Wasserburg'])
        self.level = QtWidgets.QComboBox()
        self.level.addItem('Internal', 'internal')
        self.level.addItem('With systematics', 'with_systematics')
        self.age = QtWidgets.QComboBox()
        for age in AGES:
            label = {'207Pb_corrected_age': '207-method corrected date', '208Pb_corrected_age': '208-method corrected date', 'preferred_date': 'Preferred date'}.get(age, age.replace('_age', ' date'))
            self.age.addItem(label, age)
        self.age.setCurrentIndex(AGES.index('206Pb/238U_age'))
        self.mean = QtWidgets.QPushButton('Pooled weighted mean')
        self.fit = QtWidgets.QPushButton('Concordia fit')
        self.export = QtWidgets.QPushButton('Export data CSV…')
        for widget in (self.diagram, self.level, self.age, self.mean, self.fit, self.export):
            controls.addWidget(widget)
        layout.addLayout(controls)
        self.notes = QtWidgets.QPlainTextEdit()
        self.notes.setReadOnly(True)
        self.notes.setMaximumHeight(85)
        layout.addWidget(self.notes)
        split = QtWidgets.QSplitter()
        layout.addWidget(split, 1)
        rail = QtWidgets.QWidget()
        rail_layout = QtWidgets.QVBoxLayout(rail)
        self.legend = QtWidgets.QTreeWidget()
        self.legend.setHeaderLabels(['Dataset / toggle', 'Marker', 'Colour'])
        self.legend.setMinimumWidth(280)
        self.legend.setRootIsDecorated(False)
        rail_layout.addWidget(self.legend)
        self.more = QtWidgets.QPushButton('Load more results')
        self.more.setEnabled(False)
        rail_layout.addWidget(self.more)
        split.addWidget(rail)
        right = QtWidgets.QSplitter(QtCore.Qt.Orientation.Vertical)
        self.canvas = CompilationConcordia()
        right.addWidget(self.canvas)
        self.table = QtWidgets.QTableView()
        self.model = DataFrameTableModel()
        self.table.setModel(self.model)
        self.table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QtWidgets.QAbstractItemView.SelectionMode.ExtendedSelection)
        right.addWidget(self.table)
        self.readout = QtWidgets.QPlainTextEdit()
        self.readout.setReadOnly(True)
        right.addWidget(self.readout)
        right.setSizes([360, 160, 85])
        split.addWidget(right)
        split.setSizes([340, 800])
        self.legend.itemChanged.connect(self.toggle)
        self.diagram.currentIndexChanged.connect(self.refresh)
        self.level.currentIndexChanged.connect(self.refresh)
        self.age.currentIndexChanged.connect(self.invalidate_fit)
        self.canvas.selectionChanged.connect(self.selection_changed)
        self.table.selectionModel().selectionChanged.connect(self.table_selected)
        self.mean.clicked.connect(lambda: self.pool('mean'))
        self.fit.clicked.connect(lambda: self.pool('concordia'))
        self.more.clicked.connect(self.load_more)
        self.export.clicked.connect(self.export_data)
        links.signed_in_changed.connect(self.account_changed)
        self._row_keys = []
        self.frame = pd.DataFrame()
        self.fit_lines = []

    def start(self):
        self.loading = True
        self.links.run(lambda: self.reader.open(self.identifier), self.opened,
                       title='Open compilation', on_failure=self.failed)

    def failed(self, error):
        if isValid(self):
            self.loading = False
            self.status.setText(str(error))

    def opened(self, detail):
        if not isValid(self):
            return
        self.detail = detail
        self.setWindowTitle(f'{detail["name"]} · Compilation · Studio')
        with QtCore.QSignalBlocker(self.diagram), QtCore.QSignalBlocker(self.level):
            self.diagram.setCurrentIndex(int(detail['spec']['display']['diagram'] == 'tera_wasserburg'))
            self.level.setCurrentIndex(self.level.findData(detail['spec']['display']['uncertainty_level']))
        self.canvas.datasets = {d.key: d for d in self.reader.datasets}
        with QtCore.QSignalBlocker(self.legend):
            for d in self.reader.datasets:
                item = QtWidgets.QTreeWidgetItem([d.label, '', ''])
                item.setData(0, QtCore.Qt.ItemDataRole.UserRole, d.key)
                item.setCheckState(0, QtCore.Qt.CheckState.Checked if d.ref.get('visible', True) else QtCore.Qt.CheckState.Unchecked)
                item.setToolTip(0, f'{d.key}\n' + '\n'.join(d.notes))
                self.legend.addTopLevelItem(item)
                marker = QtWidgets.QComboBox()
                marker.addItems(['circle', 'square', 'triangle', 'diamond', 'cross'])
                marker.setCurrentText(d.ref.get('style', {}).get('marker', 'square' if d.ref['kind'].startswith('tims') else 'circle'))
                marker.currentTextChanged.connect(lambda value, dataset=d: self.style(dataset, marker=value))
                self.legend.setItemWidget(item, 1, marker)
                color = QtWidgets.QComboBox()
                color.addItems([str(i+1) for i in range(len(PALETTE))])
                for i, ink in enumerate(PALETTE):
                    color.setItemData(i, QtGui.QColor(ink), QtCore.Qt.ItemDataRole.DecorationRole)
                color.setCurrentIndex(d.ref.get('style', {}).get('color_index', 0) % len(PALETTE))
                color.currentIndexChanged.connect(lambda value, dataset=d: self.style(dataset, color_index=value))
                self.legend.setItemWidget(item, 2, color)
        self.legend.header().setStretchLastSection(False)
        self.legend.header().setMinimumSectionSize(32)
        self.legend.header().setSectionResizeMode(0, QtWidgets.QHeaderView.ResizeMode.Stretch)
        for column, width in ((1, 90), (2, 58)):
            self.legend.header().setSectionResizeMode(column, QtWidgets.QHeaderView.ResizeMode.Fixed)
            self.legend.setColumnWidth(column, width)
        self.refresh()
        self.advance()

    def advance(self):
        if not isValid(self):
            return
        if not self.reader.pending:
            self.loading = False
            self.more.setEnabled(bool(self.reader.more))
            self.status.setText(f'{self.detail.get("name", "Compilation")} · read only · {sum(len(d.rows) for d in self.reader.datasets)} stored points · {self.reader.requests} requests in {self.reader.seconds:.2f} s')
            return
        self.loading = True
        self.links.run(self.reader.next, self.published, title='Read compilation source', on_failure=self.failed)

    def published(self, _datasets):
        if isValid(self):
            self.refresh()
            self.advance()

    def load_more(self):
        self.reader.load_more()
        self.more.setEnabled(False)
        self.advance()

    def account_changed(self):
        if self.reader.account != db.stored_token(self.reader.server):
            self.close()

    def style(self, dataset, **update):
        dataset.ref['style'] = {**dataset.ref.get('style', {}), **update}
        self.refresh()

    def toggle(self, item, _column):
        self.canvas.datasets[item.data(0, QtCore.Qt.ItemDataRole.UserRole)].ref['visible'] = item.checkState(0) == QtCore.Qt.CheckState.Checked
        self.refresh()

    def invalidate_fit(self, *_):
        self.generation += 1
        self.readout.clear()
        for line in self.fit_lines:
            if self.canvas._plot_item is not None and line in self.canvas._plot_item.items:
                self.canvas._plot_item.removeItem(line)
        self.fit_lines.clear()

    def refresh(self, *_):
        self.invalidate_fit()
        rows = [r for d in self.reader.datasets if d.ref.get('visible', True) for r in d.filtered()]
        self.frame = level_frame(rows, self.level.currentData())
        self.canvas.row_lookup = {r['spot_name']: r for r in rows}
        notes = [f'{d.label}: {note}' for d in self.reader.datasets for note in d.notes] + basis_warnings(rows)
        for dataset in self.reader.datasets:
            filters = dataset.ref['filters']
            if filters.get('accepted_only') and any(r['accepted'] is None for r in dataset.rows):
                notes.append(f'{dataset.label}: acceptance is not recorded for some results; Accepted only excludes them.')
            if filters.get('disc_max_pct') is not None and any(r['disc%'] is None for r in dataset.rows):
                notes.append(f'{dataset.label}: discordance is not recorded for some results; the discordance filter excludes them.')
        if any(r['basis'].get('uncertainty') is None for r in rows):
            notes.append('Unknown uncertainty levels: generic errors are excluded from fits and ellipses. Explicit stored branches remain available.')
        self.notes.setPlainText('\n'.join(dict.fromkeys(notes)))
        self.notes.setVisible(bool(notes))
        self.canvas.colours.spot_colours = {r['spot_name']: '#888888' if r['accepted'] is False else self.canvas.datasets[r['dataset_key']].color for r in rows}
        self.canvas.show_data(self.frame, diagram='wetherill' if self.diagram.currentIndex() == 0 else 'tera_wasserburg', kind='spot',
                              include_calibration_uncertainty=self.level.currentData() != 'internal', theme=active_theme(), colour_mode='spot')
        self._row_keys = self.frame.get('spot_name', pd.Series(dtype=str)).tolist()
        columns = ['dataset', 'method', 'analysis', 'sample', 'analysis_date', 'instrument', *AGES]
        with QtCore.QSignalBlocker(self.table.selectionModel()):
            self.model.set_frame(self.frame.reindex(columns=columns))
        self.canvas.select_spots(set())

    def selection_changed(self, names):
        self.invalidate_fit()
        with QtCore.QSignalBlocker(self.table.selectionModel()):
            selection = QtCore.QItemSelection()
            for index, name in enumerate(self._row_keys):
                if name in names:
                    selection.select(self.model.index(index, 0), self.model.index(index, self.model.columnCount()-1))
            self.table.selectionModel().select(selection, QtCore.QItemSelectionModel.SelectionFlag.ClearAndSelect)
        self.readout.setPlainText('\n'.join(f"{self.canvas.row_lookup[name]['dataset']} · {self.canvas.row_lookup[name]['analysis']} [{name}]" for name in sorted(names)))

    def table_selected(self, *_):
        names = {self._row_keys[index.row()] for index in self.table.selectionModel().selectedRows()}
        self.canvas.select_spots(names)

    def pool(self, kind):
        self.reader.check_account()
        frame = self.frame.copy()
        if self.canvas.selected_spots:
            frame = frame.loc[frame.spot_name.isin(self.canvas.selected_spots)]
        if frame.empty:
            return
        frame = frame.loc[frame.accepted != False]  # Rejected grey points are never pooled.
        columns = [self.age.currentData(), self.age.currentData() + '_2e'] if kind == 'mean' else [*self.canvas._ratio_columns()]
        if kind != 'mean':
            rho = 'err_corr' if self.diagram.currentIndex() == 0 else 'tw_rho'
            columns.append(rho)
        if any(column is None or column not in frame for column in columns):
            self.readout.setPlainText('The requested stored values, uncertainties or correlations are unavailable at this level.')
            return
        values = frame[columns].apply(pd.to_numeric, errors='coerce')
        valid = np.isfinite(values).all(axis=1)
        valid &= (values.iloc[:, 1] > 0) if kind == 'mean' else (values.iloc[:, 2] > 0) & (values.iloc[:, 3] > 0) & (values.iloc[:, 4].abs() <= 1)
        frame, values = frame.loc[valid], values.loc[valid]
        if len(frame) < (1 if kind == 'mean' else 3):
            self.readout.setPlainText('Too few compatible stored points for this fit at the selected uncertainty level.')
            return
        warnings = basis_warnings(frame.to_dict('records'))
        if warnings and QtWidgets.QMessageBox.warning(self, 'Check dataset bases before pooling', '\n'.join(warnings) + '\n\nPool these stored results for viewing?', QtWidgets.QMessageBox.StandardButton.Ok | QtWidgets.QMessageBox.StandardButton.Cancel) != QtWidgets.QMessageBox.StandardButton.Ok:
            return
        self.invalidate_fit()
        generation = self.generation
        points = '\n'.join(f'{r.dataset} · {r.analysis} [{r.spot_name}]' for r in frame.itertuples())
        title = 'Pooled weighted mean' if kind == 'mean' else 'Concordia fit'
        scope = f'{title} · {self.level.currentData()} · input and displayed errors 2σ\n{points}'
        arrays = [values[c].to_numpy(dtype=float) for c in columns]
        diagram = 'wetherill' if self.diagram.currentIndex() == 0 else 'tera_wasserburg'
        def calculate():
            if kind == 'mean':
                return weighted_mean_and_mswd(*arrays)
            x, y, sx, sy, rho = arrays
            return fit_record(fit_discordia(x, y, sx/2, sy/2, rho, space=diagram))
        def done(result):
            if not isValid(self) or generation != self.generation:
                return
            if kind == 'mean':
                body = 'Weighted mean ' + format_value_with_uncertainty(result['weighted_mean'], result['weighted_mean_2e']) + ' Ma (2σ)'
                probability = result['probability']
            else:
                lines = []
                for which in ('lower', 'upper'):
                    age = result.get(which + '_age_ma', np.nan)
                    if np.isfinite(age):
                        lines.append(which.title() + ' intercept ' + format_value_with_uncertainty(age, 2*result[which + '_age_1s']) + ' Ma (2σ)')
                lines.append('Fit decay constants: ' + recorded(result.get('decay_constants')))
                body = '\n'.join(lines)
                probability = result['p_value']
            body += f"\nn = {result['n']} · MSWD {format_mswd(result['mswd'])} · p = {probability:.3g}"
            self.readout.setPlainText(body + '\n\n' + scope)
            if kind == 'concordia':
                x = np.array([arrays[0].min(), arrays[0].max()])
                line = self.canvas._plot_item.plot(x, result['intercept'] + result['slope']*x, pen=pg.mkPen(active_theme().accent, width=2))
                self.fit_lines.append(line)
        self.links.run(calculate, done, title='Pooled fit', on_failure=lambda error: self.failed(error))

    def export_data(self):
        filename, _ = QtWidgets.QFileDialog.getSaveFileName(self, 'Export compilation data', 'compilation.csv', 'CSV (*.csv)')
        if filename:
            with open(filename, 'w', encoding='utf-8-sig', newline='') as output:
                output.write(export_csv(self.reader.datasets, self.level.currentData()))
