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
from UPbRPy.isochron import wetherill_point, tera_wasserburg_point
from UPbRPy.isoplot import nice_step, format_age_label


def _dash_pen(pen, dash):
    """Apply a stored dash pattern, using a dashed fallback for invalid text."""
    if dash:
        try:
            pattern = [float(value) for value in dash.split()]
            if not pattern or len(pattern) % 2 or not all(np.isfinite(v) and v > 0 for v in pattern):
                raise ValueError
            pen.setDashPattern(pattern)
        except (ValueError, AttributeError):
            pen.setStyle(QtCore.Qt.PenStyle.DashLine)
    return pen


class _DatasetDelegate(QtWidgets.QStyledItemDelegate):
    """Draw a two-line legend entry without permanent row editors."""

    def __init__(self, view):
        super().__init__(view.legend)
        self.view = view

    def sizeHint(self, option, index):
        return QtCore.QSize(280, 88)

    @staticmethod
    def edit_rect(rect):
        return QtCore.QRect(rect.right() - 28, rect.top() + 6, 26, 26)

    def paint(self, painter, option, index):
        dataset = self.view.canvas.datasets[index.data(QtCore.Qt.ItemDataRole.UserRole)]
        opt = QtWidgets.QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        opt.text = ''
        opt.features &= ~QtWidgets.QStyleOptionViewItem.ViewItemFeature.HasCheckIndicator
        style = opt.widget.style()
        style.drawControl(QtWidgets.QStyle.ControlElement.CE_ItemViewItem, opt, painter, opt.widget)
        check = QtWidgets.QStyleOptionViewItem(option)
        check.rect = self.check_rect(option.rect)
        check.state |= (QtWidgets.QStyle.StateFlag.State_On if index.data(QtCore.Qt.ItemDataRole.CheckStateRole) == QtCore.Qt.CheckState.Checked.value
                        else QtWidgets.QStyle.StateFlag.State_Off)
        style.drawPrimitive(QtWidgets.QStyle.PrimitiveElement.PE_IndicatorItemViewItemCheck, check, painter, opt.widget)
        painter.save()
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        rect = option.rect
        x, y = rect.left() + 40, rect.top() + 22
        painter.setPen(_dash_pen(QtGui.QPen(QtGui.QColor(dataset.color), 1.5), dataset.ref['style'].get('dash')))
        painter.drawLine(QtCore.QPointF(x - 12, y), QtCore.QPointF(x + 12, y))
        painter.translate(x, y)
        painter.scale(9, 9)
        painter.setPen(QtGui.QPen(QtGui.QColor(dataset.color), .14))
        painter.setBrush(QtGui.QColor(dataset.color))
        painter.drawPath(pg.graphicsItems.ScatterPlotItem.Symbols[dataset.marker])
        painter.restore()
        painter.save()
        ink = option.palette.color(QtGui.QPalette.ColorRole.Text)
        if option.state & QtWidgets.QStyle.StateFlag.State_Selected:
            ink = option.palette.color(QtGui.QPalette.ColorRole.HighlightedText)
        painter.setPen(ink)
        font = option.font
        painter.setFont(font)
        metrics = QtGui.QFontMetrics(font)
        width = max(20, rect.width() - 94)
        text_layout = QtGui.QTextLayout(dataset.label, font)
        text_layout.beginLayout()
        first = text_layout.createLine()
        first.setLineWidth(width)
        start = first.textLength()
        first.draw(painter, QtCore.QPointF(rect.left() + 62, rect.top() + 8))
        if start < len(dataset.label):
            remainder = dataset.label[start:].strip()
            painter.drawText(QtCore.QRect(rect.left() + 62, rect.top() + 8 + metrics.height(), width, metrics.height()),
                             QtCore.Qt.AlignmentFlag.AlignLeft | QtCore.Qt.AlignmentFlag.AlignVCenter,
                             metrics.elidedText(remainder, QtCore.Qt.TextElideMode.ElideRight, width))
        text_layout.endLayout()
        painter.setPen(QtGui.QColor(active_theme().muted))
        metadata, count = index.data(QtCore.Qt.ItemDataRole.UserRole + 1)
        painter.drawText(QtCore.QRect(rect.left() + 62, rect.top() + 48, max(20, rect.width() - 72), 18),
                         QtCore.Qt.AlignmentFlag.AlignLeft, metrics.elidedText(metadata, QtCore.Qt.TextElideMode.ElideRight, max(20, rect.width() - 72)))
        painter.drawText(QtCore.QRect(rect.left() + 62, rect.top() + 67, max(20, rect.width() - 72), 18),
                         QtCore.Qt.AlignmentFlag.AlignLeft, count)
        painter.drawText(self.edit_rect(rect), QtCore.Qt.AlignmentFlag.AlignCenter, '⋯')
        painter.restore()

    def editorEvent(self, event, model, option, index):
        if event.type() in (QtCore.QEvent.Type.MouseButtonPress, QtCore.QEvent.Type.MouseButtonRelease):
            if self.check_rect(option.rect).contains(event.position().toPoint()):
                option.widget.setCurrentIndex(index)
                option.widget.setFocus(QtCore.Qt.FocusReason.MouseFocusReason)
                if event.type() == QtCore.QEvent.Type.MouseButtonRelease and event.button() == QtCore.Qt.MouseButton.LeftButton:
                    checked = index.data(QtCore.Qt.ItemDataRole.CheckStateRole) == QtCore.Qt.CheckState.Checked.value
                    model.setData(index, QtCore.Qt.CheckState.Unchecked if checked else QtCore.Qt.CheckState.Checked, QtCore.Qt.ItemDataRole.CheckStateRole)
                return True
        if event.type() == QtCore.QEvent.Type.MouseButtonRelease and self.edit_rect(option.rect).contains(event.position().toPoint()):
            self.view._edit_style(index)
            return True
        if event.type() in (QtCore.QEvent.Type.MouseButtonPress, QtCore.QEvent.Type.MouseButtonRelease):
            return False
        return super().editorEvent(event, model, option, index)

    @staticmethod
    def check_rect(rect):
        return QtCore.QRect(rect.left() + 10, rect.top() + 13, 18, 18)


class _CompilationTableModel(DataFrameTableModel):
    """Keep full identities in tooltips and label stored dates with units."""

    def data(self, index, role=QtCore.Qt.ItemDataRole.DisplayRole):
        if index.isValid():
            column = self.frame.columns[index.column()]
            if role == QtCore.Qt.ItemDataRole.ToolTipRole:
                return str(self.frame.iloc[index.row(), index.column()])
            if column in AGES:
                if role == QtCore.Qt.ItemDataRole.TextAlignmentRole:
                    return QtCore.Qt.AlignmentFlag.AlignRight | QtCore.Qt.AlignmentFlag.AlignVCenter
                if role == QtCore.Qt.ItemDataRole.FontRole:
                    font = QtGui.QFontDatabase.systemFont(QtGui.QFontDatabase.SystemFont.FixedFont)
                    return font
        return super().data(index, role)

    def headerData(self, section, orientation, role=QtCore.Qt.ItemDataRole.DisplayRole):
        if (orientation == QtCore.Qt.Orientation.Horizontal and role == QtCore.Qt.ItemDataRole.DisplayRole
                and 0 <= section < len(self.frame.columns)):
            column = self.frame.columns[section]
            return column.replace('_age', '').replace('_', ' ').title() if column not in AGES else column.replace('_age', '').replace('_', ' ') + ' (Ma)'
        return super().headerData(section, orientation, role)


class CompilationConcordia(ConcordiaReviewWidget):
    """Reuse the native concordia geometry with dataset styles and provenance."""

    def __init__(self):
        super().__init__()
        self.datasets = {}
        self.row_lookup = {}

    def _initial_range(self, concordia_x, concordia_y):
        """Include complete stored 2σ ellipses and the nearest curve segment."""
        if not len(self._point_xy):
            return [[0, 1], [0, 1]]
        from scipy.optimize import minimize_scalar
        errors = np.nan_to_num(self._visible_errors, nan=0., posinf=0., neginf=0.)
        low = np.min(self._point_xy - np.abs(errors), axis=0)
        high = np.max(self._point_xy + np.abs(errors), axis=0)
        center = self._point_xy.mean(axis=0)
        scale = np.maximum(high - low, np.maximum(np.abs(center) * 1e-6, 1e-9))
        point = wetherill_point if self._diagram == 'wetherill' else tera_wasserburg_point
        nearest = minimize_scalar(lambda age: np.sum(((np.asarray(point(age)) - center) / scale) ** 2),
                                  bounds=(.001, 4567.3), method='bounded', options={'xatol': 1e-8})
        curve = np.asarray(point(nearest.x))
        low, high = np.minimum(low, curve), np.maximum(high, curve)
        padding = np.maximum(high - low, scale) * .16
        return np.column_stack((low - padding, high + padding)).tolist()

    def _draw(self, *, preserve_view=False):
        super()._draw(preserve_view=preserve_view)
        if self._plot_item is None:
            return
        self._plot_item.setTitle('Concordia · stored ratios · ellipses 2σ · curve ages in Ma', color=self._theme.muted, size='12px')
        labels = ('²⁰⁷Pb/²³⁵U', '²⁰⁶Pb/²³⁸U') if self._diagram == 'wetherill' else ('²³⁸U/²⁰⁶Pb', '²⁰⁷Pb/²⁰⁶Pb')
        for axis, label in zip(('bottom', 'left'), labels):
            self._plot_item.setLabel(axis, label + ' (ratio)', color=self._theme.axis_text, size='14px')

    def _update_concordia_labels(self):
        """Retain readable age ticks even in sub-Ma TIMS viewports."""
        super()._update_concordia_labels()
        if self._plot_item is None or self._curve is None:
            return
        plot = self._plot_item
        lo, hi = self._visible_age_interval(plot.vb.viewRange())
        if not 0 < hi - lo < 1:
            return
        for item in self._age_items:
            plot.removeItem(item)
        self._age_items = []
        self._label_step = step = nice_step((hi - lo) / 7)
        point = wetherill_point if self._diagram == 'wetherill' else tera_wasserburg_point
        accepted, rectangles = [], []
        for age in np.arange(np.ceil(lo / step) * step, hi, step):
            x, y = map(float, point(age))
            label = pg.TextItem(format_age_label(age, step), color=self._theme.muted)
            font = QtGui.QFont()
            font.setPixelSize(12)
            label.setFont(font)
            label.setAcceptedMouseButtons(QtCore.Qt.MouseButton.NoButton)
            plot.addItem(label, ignoreBounds=True)
            position = plot.vb.mapViewToScene(QtCore.QPointF(x, y))
            self._place_text(label, position + QtCore.QPointF(5, -8))
            rect = label.sceneBoundingRect().adjusted(-4, -3, 4, 3)
            if any(rect.intersects(other) for other in rectangles):
                plot.removeItem(label)
                continue
            marker = pg.ScatterPlotItem([x], [y], size=4, pen=None, brush=self._theme.muted)
            marker.setAcceptedMouseButtons(QtCore.Qt.MouseButton.NoButton)
            plot.addItem(marker, ignoreBounds=True)
            self._age_items.extend((label, marker))
            rectangles.append(rect)
            accepted.append(age)
        self._label_ages = np.asarray(accepted)

    def _update_selection_style(self, *, positions_changed=False):
        super()._update_selection_style(positions_changed=positions_changed)
        if self._scatter is None:
            return
        self._scatter.setSymbol([self.datasets[self.row_lookup[p[0]]['dataset_key']].marker for p in self._points])
        for name, ellipse, _color in self._ellipses:
            dataset = self.datasets[self.row_lookup[name]['dataset_key']]
            pen = QtGui.QPen(ellipse.opts['pen'])
            _dash_pen(pen, dataset.ref.get('style', {}).get('dash'))
            tims = dataset.ref['kind'].startswith('tims')
            color = pen.color()
            dimmed = bool(self.selected_spots) and name not in self.selected_spots
            color.setAlpha(65 if dimmed else 220 if tims else 115)
            pen.setColor(color)
            pen.setWidthF(1.8 if name in self.selected_spots else 1.5 if tims else 1)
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
        self.resize(1200, 740)
        self.setMinimumSize(1000, 660)
        self.links, self.identifier = links, identifier
        self.reader = CompilationReader(server)
        self.generation = 0
        self.loading = False
        self.detail = {}
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(18, 14, 18, 14)
        layout.setSpacing(10)
        self.title = QtWidgets.QLabel('Compilation')
        self.title.setTextFormat(QtCore.Qt.TextFormat.PlainText)
        title_font = self.title.font()
        title_font.setPointSizeF(18)
        title_font.setBold(True)
        self.title.setFont(title_font)
        self.title.setSizePolicy(QtWidgets.QSizePolicy.Policy.Ignored, QtWidgets.QSizePolicy.Policy.Fixed)
        layout.addWidget(self.title)
        self.status = QtWidgets.QLabel('Loading stored compilation…')
        self.status.setStyleSheet(f'color: {active_theme().muted};')
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        controls = QtWidgets.QHBoxLayout()
        self.diagram = QtWidgets.QComboBox()
        self.diagram.addItems(['Wetherill', 'Tera-Wasserburg'])
        self.level = QtWidgets.QComboBox()
        self.level.addItem('Internal', 'internal')
        self.level.addItem('With systematics', 'with_systematics')
        self.diagram.setAccessibleName('Diagram')
        self.level.setAccessibleName('Uncertainty level')
        self.age = QtWidgets.QComboBox()
        for age in AGES:
            label = {'207Pb_corrected_age': '207-method corrected date', '208Pb_corrected_age': '208-method corrected date', 'preferred_date': 'Preferred date'}.get(age, age.replace('_age', ' date'))
            self.age.addItem(label, age)
        self.age.setCurrentIndex(AGES.index('206Pb/238U_age'))
        self.age.setAccessibleName('Weighted mean date')
        self.mean = QtWidgets.QPushButton('Weighted mean')
        self.mean.setAccessibleName('Pooled weighted mean')
        self.mean.setToolTip('Pool selected stored dates, or all visible points when nothing is selected.')
        self.fit = QtWidgets.QPushButton('Concordia fit')
        self.export = QtWidgets.QPushButton('Export data CSV…')
        controls.addWidget(self.diagram)
        controls.addWidget(self.level)
        controls.addSpacing(12)
        controls.addWidget(QtWidgets.QLabel('Fit'))
        fit_group = QtWidgets.QFrame()
        fit_group.setObjectName('CompilationFitGroup')
        self.mean.setObjectName('CompilationMean')
        self.fit.setObjectName('CompilationFit')
        fit_group.setStyleSheet('QPushButton#CompilationMean { border-top-right-radius: 0; border-bottom-right-radius: 0; } '
                               'QPushButton#CompilationFit { border-top-left-radius: 0; border-bottom-left-radius: 0; }')
        fit_layout = QtWidgets.QHBoxLayout(fit_group)
        fit_layout.setContentsMargins(0, 0, 0, 0)
        fit_layout.setSpacing(0)
        for button in (self.mean, self.fit):
            fit_layout.addWidget(button)
        from GUI.common_pb_picker import CommonPbAnchorControls
        self.fit_options = QtWidgets.QToolButton()
        self.fit_options.setText('Fit options')
        self.fit_options.setPopupMode(QtWidgets.QToolButton.ToolButtonPopupMode.InstantPopup)
        fit_menu = QtWidgets.QMenu(self.fit_options)
        options = QtWidgets.QWidget()
        options_form = QtWidgets.QVBoxLayout(options)
        self.fit_model = QtWidgets.QComboBox()
        for label in ('Analytical errors only', 'Equal weights, errors ignored', 'Analytical errors + excess scatter'):
            self.fit_model.addItem(label)
        options_form.addWidget(self.fit_model)
        self.anchor_controls = CommonPbAnchorControls(self.reader.server, parent=self)
        options_form.addWidget(self.anchor_controls)
        action = QtWidgets.QWidgetAction(fit_menu)
        action.setDefaultWidget(options)
        fit_menu.addAction(action)
        self.fit_options.setMenu(fit_menu)
        controls.addWidget(self.fit_options)
        controls.addWidget(fit_group)
        controls.addWidget(self.age)
        controls.addStretch(1)
        controls.addWidget(self.export)
        layout.addLayout(controls)
        self.notes = QtWidgets.QPlainTextEdit()
        self.notes.setReadOnly(True)
        self.notes.setMaximumHeight(72)
        self.notes.setMinimumHeight(40)
        self.notes.setPlaceholderText('No resolution or compatibility notes.')
        self.notes.setAccessibleName('Resolution and compatibility notes')
        split = self.split = QtWidgets.QSplitter()
        split.setChildrenCollapsible(False)
        split.setHandleWidth(7)
        layout.addWidget(split, 1)
        rail = QtWidgets.QWidget()
        rail_layout = QtWidgets.QVBoxLayout(rail)
        rail_layout.setContentsMargins(0, 0, 6, 0)
        rail_layout.addWidget(QtWidgets.QLabel('Datasets'))
        self.legend = QtWidgets.QTreeWidget()
        self.legend.setHeaderLabels(['Datasets'])
        self.legend.setHeaderHidden(True)
        self.legend.setMinimumWidth(250)
        self.legend.setUniformRowHeights(True)
        self.legend.setItemDelegate(_DatasetDelegate(self))
        self.legend.setAccessibleName('Dataset visibility and styles; activate a row to edit its style')
        self.legend.setContextMenuPolicy(QtCore.Qt.ContextMenuPolicy.CustomContextMenu)
        self.legend.customContextMenuRequested.connect(lambda pos: self._edit_style(self.legend.indexAt(pos)))
        self.legend.activated.connect(self._edit_style)
        self.legend.setRootIsDecorated(False)
        rail_layout.addWidget(self.legend)
        self.more = QtWidgets.QPushButton('Load more results')
        self.more.setEnabled(False)
        rail_layout.addWidget(self.more)
        split.addWidget(rail)
        right = self.right_split = QtWidgets.QSplitter(QtCore.Qt.Orientation.Vertical)
        right.setChildrenCollapsible(False)
        right.setHandleWidth(7)
        self.canvas = CompilationConcordia()
        self.canvas.setMinimumSize(400, 230)
        right.addWidget(self.canvas)
        bottom = QtWidgets.QWidget()
        bottom_layout = QtWidgets.QVBoxLayout(bottom)
        bottom_layout.setContentsMargins(0, 0, 0, 0)
        bottom_layout.setSpacing(6)
        self.table_title = QtWidgets.QLabel('Stored points · dates in Ma')
        bottom_layout.addWidget(self.table_title)
        self.table = QtWidgets.QTableView()
        self.model = _CompilationTableModel()
        self.table.setModel(self.model)
        self.table.setMinimumHeight(100)
        self.table.setTextElideMode(QtCore.Qt.TextElideMode.ElideMiddle)
        self.table.setWordWrap(False)
        self.table.setShowGrid(False)
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().hide()
        self.table.horizontalHeader().setMinimumSectionSize(80)
        self.table.horizontalHeader().setDefaultSectionSize(150)
        self.table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QtWidgets.QAbstractItemView.SelectionMode.ExtendedSelection)
        bottom_layout.addWidget(self.table, 1)
        bottom_layout.addWidget(QtWidgets.QLabel('Fit details'))
        self.readout = QtWidgets.QPlainTextEdit()
        self.readout.setReadOnly(True)
        self.readout.setAccessibleName('Fit inputs and results')
        self.readout.setMinimumHeight(64)
        self.readout.setMaximumHeight(100)
        bottom_layout.addWidget(self.readout)
        bottom_layout.addWidget(self.notes)
        right.addWidget(bottom)
        right.setSizes([360, 380])
        split.addWidget(right)
        split.setSizes([310, 930])
        split.setStretchFactor(0, 0)
        split.setStretchFactor(1, 1)
        self.legend.itemChanged.connect(self.toggle)
        self.diagram.currentIndexChanged.connect(self.refresh)
        self.level.currentIndexChanged.connect(self.refresh)
        self.age.currentIndexChanged.connect(self.invalidate_fit)
        self.canvas.selectionChanged.connect(self.selection_changed)
        self.table.selectionModel().selectionChanged.connect(self.table_selected)
        self.mean.clicked.connect(lambda: self.pool('mean'))
        self.fit.clicked.connect(lambda: self.pool('concordia'))
        self.anchor_controls.changed.connect(self.invalidate_fit)
        self.fit_model.currentIndexChanged.connect(self.invalidate_fit)
        self.more.clicked.connect(self.load_more)
        self.export.clicked.connect(self.export_data)
        links.signed_in_changed.connect(self.account_changed)
        self._row_keys = []
        self.frame = pd.DataFrame()
        self.fit_lines = []
        self._table_sized = False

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
        self.title.setText(detail['name'])
        self.title.setToolTip(detail['name'])
        with QtCore.QSignalBlocker(self.legend):
            self.legend.clear()
            for d in self.reader.datasets:
                item = QtWidgets.QTreeWidgetItem([d.label])
                item.setData(0, QtCore.Qt.ItemDataRole.UserRole, d.key)
                item.setCheckState(0, QtCore.Qt.CheckState.Checked if d.ref.get('visible', True) else QtCore.Qt.CheckState.Unchecked)
                self.legend.addTopLevelItem(item)
        self.legend.header().setSectionResizeMode(0, QtWidgets.QHeaderView.ResizeMode.Stretch)
        self.refresh()
        self.advance()

    def advance(self):
        if not isValid(self):
            return
        if not self.reader.pending:
            self.loading = False
            self.more.setEnabled(bool(self.reader.more))
            self.status.setText(f'read only · {sum(len(d.rows) for d in self.reader.datasets)} stored points · {self.reader.requests} requests in {self.reader.seconds:.2f} s')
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

    def _edit_style(self, index):
        """Open local marker, colour and line-style choices for one dataset."""
        if not index.isValid():
            return
        dataset = self.canvas.datasets[index.data(QtCore.Qt.ItemDataRole.UserRole)]
        menu = QtWidgets.QMenu(self.legend)
        menu.setAttribute(QtCore.Qt.WidgetAttribute.WA_DeleteOnClose)
        for title, key, choices, current in (
            ('Marker', 'marker', [(name.title(), name) for name in ('circle', 'square', 'triangle', 'diamond', 'cross')],
             dataset.ref['style'].get('marker', 'square' if dataset.ref['kind'].startswith('tims') else 'circle')),
            ('Colour', 'color_index', [(name, i) for i, name in enumerate(('Blue', 'Vermilion', 'Green', 'Purple', 'Orange', 'Sky blue', 'Black', 'Yellow'))],
             dataset.ref['style'].get('color_index', 0) % len(PALETTE)),
            ('Line', 'dash', [('Solid', ''), ('Dashed', '5 3'), ('Dotted', '1 3'), ('Dash-dot', '7 2 2 2')], dataset.ref['style'].get('dash', '')),
        ):
            sub = menu.addMenu(title)
            group = QtGui.QActionGroup(sub)
            for label, value in choices:
                action = sub.addAction(label)
                action.setCheckable(True)
                action.setChecked(value == current)
                group.addAction(action)
                if key == 'color_index':
                    pixmap = QtGui.QPixmap(14, 14)
                    pixmap.fill(QtGui.QColor(PALETTE[value]))
                    action.setIcon(QtGui.QIcon(pixmap))
                action.triggered.connect(lambda _checked=False, k=key, v=value: self.style(dataset, **{k: v}))
        self._style_menu = menu
        menu.popup(self.legend.viewport().mapToGlobal(self.legend.visualRect(index).topRight()))

    def _show_scope(self):
        """Explain current fit scope with a bounded preview of point identities."""
        frame = self.frame
        if self.canvas.selected_spots and not frame.empty:
            frame = frame.loc[frame.spot_name.isin(self.canvas.selected_spots)]
        if not frame.empty:
            frame = frame.loc[frame.accepted != False]
        if frame.empty:
            scope = 'No stored points available for fitting in the current scope.'
        else:
            counts = frame.groupby('dataset', sort=False).size()
            scope = f'{len(frame)} points available · ' + '; '.join(f'{name}: {count}' for name, count in counts.items())
        samples=frame['sample'].dropna().astype(str).unique() if 'sample' in frame else []
        self.anchor_controls.sample=str(samples[0]) if len(samples)==1 else ''
        heading = f'{scope}\n{self.level.currentText()} ({self.level.currentData()}) · input and displayed errors 2σ · select points to limit a fit.'
        points = '\n'.join(f'{r.dataset} · {r.analysis} [{r.spot_name}]' for r in frame.head(12).itertuples())
        if len(frame) > 12:
            points += f'\n… {len(frame) - 12} more points in the table.'
        self.readout.setPlainText(heading + ('\n' + points if points else ''))

    def toggle(self, item, _column):
        self.canvas.datasets[item.data(0, QtCore.Qt.ItemDataRole.UserRole)].ref['visible'] = item.checkState(0) == QtCore.Qt.CheckState.Checked
        self.refresh()

    def invalidate_fit(self, *_):
        self.generation += 1
        self._show_scope()
        for line in self.fit_lines:
            if self.canvas._plot_item is not None and line in self.canvas._plot_item.items:
                self.canvas._plot_item.removeItem(line)
        self.fit_lines.clear()

    def refresh(self, *_):
        self.invalidate_fit()
        filtered = {d.key: d.filtered() for d in self.reader.datasets}
        rows = [r for d in self.reader.datasets if d.ref.get('visible', True) for r in filtered[d.key]]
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
        date_columns = ['206Pb/238U_age', '207Pb/235U_age', '207Pb/206Pb_age', 'preferred_date']
        columns = ['dataset', 'sample', 'analysis', 'method', *date_columns,
                   *(age for age in AGES if age not in date_columns), 'analysis_date', 'instrument']
        with QtCore.QSignalBlocker(self.table.selectionModel()):
            self.model.set_frame(self.frame.reindex(columns=columns))
        self.canvas.select_spots(set())
        self._show_scope()
        self.legend.viewport().update()
        if not self._table_sized:
            for i, width in enumerate((185, 180, 90, 100)):
                self.table.setColumnWidth(i, width)
            self._table_sized = True
        self.table_title.setText(f'Stored points · {len(self.frame)} shown · dates in Ma')
        with QtCore.QSignalBlocker(self.legend):
            for i, dataset in enumerate(self.reader.datasets):
                dates = sorted({str(r['analysis_date'])[:10] for r in dataset.rows if r.get('analysis_date')})
                date = dates[0] if len(dates) == 1 else f'{dates[0]} – {dates[-1]}' if dates else 'date not recorded'
                method = 'TIMS' if dataset.ref['kind'].startswith('tims') else 'LA-ICP-MS'
                item = self.legend.topLevelItem(i)
                item.setData(0, QtCore.Qt.ItemDataRole.UserRole + 1,
                             (f'{method} · {date}', f'{len(filtered[dataset.key])} / {len(dataset.rows)} points'))
                item.setToolTip(0, dataset.label + '\n' + dataset.key + '\n' + f'{method} · {date}\n' +
                                '\n'.join(dataset.notes) + '\nClick ⋯ or activate the row to edit its style.')

    def selection_changed(self, names):
        self.invalidate_fit()
        with QtCore.QSignalBlocker(self.table.selectionModel()):
            selection = QtCore.QItemSelection()
            for index, name in enumerate(self._row_keys):
                if name in names:
                    selection.select(self.model.index(index, 0), self.model.index(index, self.model.columnCount()-1))
            self.table.selectionModel().select(selection, QtCore.QItemSelectionModel.SelectionFlag.ClearAndSelect)
        self._show_scope()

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
        try:
            anchor = self.anchor_controls.anchor() if kind != 'mean' else None
        except ValueError as error:
            self.readout.setPlainText(str(error))
            return
        measured_provenance = self.anchor_controls.provenance() if kind != 'mean' else None
        fit_model = self.fit_model.currentIndex()+1
        def calculate():
            if kind == 'mean':
                return weighted_mean_and_mswd(*arrays)
            x, y, sx, sy, rho = arrays
            record = fit_record(fit_discordia(x, y, sx/2, sy/2, rho, space=diagram,
                                             model=fit_model, anchor=anchor))
            record['measured_common_pb'] = measured_provenance
            return record
        def done(result):
            if not isValid(self) or generation != self.generation:
                return
            if kind == 'mean':
                body = 'Weighted mean ' + format_value_with_uncertainty(result['weighted_mean'], result['weighted_mean_2e']) + ' Ma (2σ)'
                probability = result['probability']
            else:
                self.last_fit_record = result
                lines = []
                if measured_provenance:
                    lines.append("Measured common Pb · pinned revisions: " + ", ".join(r["revision_id"] for r in measured_provenance["records"]))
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
