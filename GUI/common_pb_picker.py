"""Progressive measured common-Pb choices and shared composition controls."""
from copy import deepcopy
import time

from PySide6 import QtCore, QtWidgets
from shiboken6 import isValid

from GUI.workers import FunctionWorker
from UPbRPy.common_pb_measured import MeasuredCommonPb
from UPbRPy.integration import upbdb as db


class CompositionReader:
    """One bounded page per request, using Studio's account/ETag cache."""

    def __init__(self, server, *, sample='', mineral=''):
        self.server = db.normalize_server(server)
        self.account = db.stored_token(self.server)
        self.sample, self.mineral = sample, mineral
        self.cursor = None
        self.records = []
        self.offline = False
        self.include_superseded = False
        self.requests = 0
        self.seconds = 0.
        self._seen = set()

    def page(self, *, sample=None, more=False):
        """Read the first or next page; retain cached pages only on connection loss."""
        if db.stored_token(self.server) != self.account:
            raise db.AuthenticationRequired('The Studio account changed. Reopen measured common Pb.')
        query = self.sample if sample is None else sample
        params = {'limit': 100}
        if self.include_superseded:
            params['include_superseded'] = 'true'
        if query:
            params['sample'] = query
        if more and self.cursor:
            params['after'] = self.cursor
        started = time.monotonic()
        self.requests += 1
        offline = False
        try:
            payload, cursor = db._tims_read(self.server, 'tims/pb-compositions', params)
        except db.ConnectionFailed:
            key = (self.server, self.account, 'tims/pb-compositions', tuple(sorted(params.items())))
            with db._tims_lock:
                cached = db._tims_responses.get(key)
                if cached is None:
                    raise
                payload, cursor = deepcopy(cached[1]), cached[2]
            offline = True
        except db.DatabaseError as error:
            if error.status:
                raise db.DatabaseError(f'HTTP {error.status}: {error.message} · {error.details[:200]}',
                                       status=error.status,details=error.details) from error
            raise
        finally:
            self.seconds += time.monotonic()-started
        if db.stored_token(self.server) != self.account:
            raise db.AuthenticationRequired('The Studio account changed. Reopen measured common Pb.')
        records = payload.get('items', []) if isinstance(payload, dict) else payload
        if not isinstance(records, list):
            raise ValueError('The server returned no composition list.')
        if not more:
            self.records, self._seen = [], set()
            self.sample = query
        self.records.extend(deepcopy(records))
        if cursor and cursor in self._seen:
            raise ValueError('The server repeated a composition page cursor.')
        if cursor:
            self._seen.add(cursor)
        self.cursor, self.offline = cursor, offline
        return dict(records=deepcopy(self.records),cursor=cursor,offline=offline,
                    requests=self.requests,seconds=self.seconds)

    def preferred(self, records=None):
        """Same mineral first, then last leach step or newest unstepped record."""
        rows = self.records if records is None else records
        rows=sorted(rows,key=lambda r:str(r.get('created_at') or ''),reverse=True)
        return sorted(rows,key=lambda r: (r.get('mineral') != self.mineral,
            -(r.get('leach_step_ordinal') if r.get('leach_step_ordinal') is not None else -1)))


def pinned_records(rows):
    """Copy precisely the authoritative contract C record fields."""
    keys=('revision_id','content_hash','label','sample_id','r64','r74','r84','cov')
    return [{k:deepcopy(row[k]) for k in keys} for row in rows]


class MeasuredCommonPbDialog(QtWidgets.QDialog):
    """Shared session, Review and Compile picker; requests run off the UI thread."""

    def __init__(self, server, *, sample='', mineral='', pinned=None, parent=None):
        super().__init__(parent)
        self.setWindowTitle('Measured common Pb')
        self.resize(760,520)
        self.reader = CompositionReader(server,sample=sample,mineral=mineral)
        self.pinned = MeasuredCommonPb.from_dict(pinned) if pinned else None
        self.reader.include_superseded = bool(pinned)
        self.composition = self.pinned
        self._generation = 0
        self._busy = False
        self._workers = {}
        self._rows = []
        self._chosen = {r['revision_id']: r for r in self.pinned.records} if self.pinned else {}
        layout=QtWidgets.QVBoxLayout(self)
        row=QtWidgets.QHBoxLayout()
        self.search=QtWidgets.QLineEdit(sample)
        self.search.setPlaceholderText('Search sample names, including other samples')
        self.search.setAccessibleName('Composition sample search')
        self.search_button=QtWidgets.QPushButton('Search')
        row.addWidget(self.search,1);row.addWidget(self.search_button)
        layout.addLayout(row)
        self.status=QtWidgets.QLabel('Choose one composition or several for a weighted mean.')
        self.status.setWordWrap(True);self.status.setTextFormat(QtCore.Qt.TextFormat.PlainText)
        layout.addWidget(self.status)
        self.table=QtWidgets.QTreeWidget()
        self.table.setHeaderLabels(['Composition','Sample','Mineral','Step','Created'])
        self.table.setRootIsDecorated(False)
        self.table.setSelectionMode(QtWidgets.QAbstractItemView.SelectionMode.ExtendedSelection)
        self.table.setUniformRowHeights(True)
        self.table.header().setSectionResizeMode(0,QtWidgets.QHeaderView.ResizeMode.Stretch)
        layout.addWidget(self.table,1)
        self.more=QtWidgets.QPushButton('Load more')
        self.more.setEnabled(False);layout.addWidget(self.more)
        self.clear=QtWidgets.QPushButton('Clear selection')
        self.clear.clicked.connect(self._clear_selection)
        layout.addWidget(self.clear)
        form=QtWidgets.QFormLayout()
        self.extra=QtWidgets.QDoubleSpinBox();self.extra.setRange(0,100);self.extra.setDecimals(4)
        self.extra.setSuffix(' %');self.extra.setValue(self.pinned.extra_rel_1s_pct if self.pinned else 0.)
        form.addRow('Extra relative uncertainty (1σ)',self.extra);layout.addLayout(form)
        self.resolved=QtWidgets.QLabel('No composition selected.')
        self.resolved.setTextFormat(QtCore.Qt.TextFormat.PlainText)
        self.resolved.setWordWrap(True);layout.addWidget(self.resolved)
        self.buttons=QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.StandardButton.Ok|QtWidgets.QDialogButtonBox.StandardButton.Cancel)
        self.buttons.accepted.connect(self.accept);self.buttons.rejected.connect(self.reject)
        layout.addWidget(self.buttons)
        self.table.itemSelectionChanged.connect(self._selection)
        self.extra.valueChanged.connect(self._selection)
        self.search_button.clicked.connect(lambda:self.load())
        self.search.returnPressed.connect(lambda:self.load())
        self.more.clicked.connect(lambda:self.load(more=True))
        self._resolve()
        QtCore.QTimer.singleShot(0,self.load)

    def load(self, *, more=False):
        if self._busy:
            return
        self._busy=True
        self._generation+=1
        generation=self._generation
        query=self.search.text().strip()
        self.more.setEnabled(False);self.search_button.setEnabled(False)
        self.status.setText('Loading compositions…')
        worker=FunctionWorker(lambda:self.reader.page(sample=query,more=more))
        self._workers[generation]=worker
        worker.signals.succeeded.connect(self._published)
        worker.signals.failed.connect(self._failed)
        worker.signals.finished.connect(lambda:self._workers.pop(generation,None))
        QtCore.QThreadPool.globalInstance().start(worker)

    @QtCore.Slot(str,str)
    def _failed(self,message,_traceback):
        if not isValid(self):return
        self._busy=False;self.search_button.setEnabled(True)
        self.status.setText(message)
        self.more.setEnabled(bool(self.reader.cursor))

    @QtCore.Slot(object)
    def _published(self,result):
        if not isValid(self):return
        self._busy=False;self.search_button.setEnabled(True)
        self._rows=result['records']
        # Preserve pins and selections while paging/searching. Never replace a
        # pinned revision with a newer current revision of the same material.
        selected=set(self._chosen)
        rows=self.reader.preferred([r for r in self._rows if r.get('is_current',True) or r.get('revision_id') in selected])
        if not selected and rows:
            selected={rows[0]['revision_id']}
        scroll=self.table.verticalScrollBar().value()
        current=self.table.currentItem()
        current_id=current.data(0,QtCore.Qt.ItemDataRole.UserRole)['revision_id'] if current else None
        existing={self.table.topLevelItem(i).data(0,QtCore.Qt.ItemDataRole.UserRole)['revision_id']:self.table.topLevelItem(i)
                  for i in range(self.table.topLevelItemCount())}
        incoming={row['revision_id'] for row in rows}
        append_only=bool(existing) and set(existing).issubset(incoming)
        with QtCore.QSignalBlocker(self.table):
            if not append_only:
                self.table.clear();existing={}
            for row in rows:
                item=existing.get(row['revision_id'])
                if item is None:
                    item=QtWidgets.QTreeWidgetItem()
                    self.table.addTopLevelItem(item)
                for column,key in enumerate(('label','sample_name','mineral','leach_step','created_at')):
                    item.setText(column,str(row.get(key) or ''))
                item.setData(0,QtCore.Qt.ItemDataRole.UserRole,row)
                item.setToolTip(0,str(row.get('revision_id','')))
                item.setSelected(row['revision_id'] in selected)
                if row['revision_id']==current_id:
                    self.table.setCurrentItem(item,0,QtCore.QItemSelectionModel.SelectionFlag.NoUpdate)
        if append_only:self.table.verticalScrollBar().setValue(scroll)
        self.more.setEnabled(bool(result['cursor']))
        pin_ids={r['revision_id'] for r in self.pinned.records} if self.pinned else set()
        newer=any(r.get('revision_id') in pin_ids and (r.get('superseded_by') or r.get('is_current') is False) for r in self._rows)
        status='Offline · last cached compositions' if result['offline'] else 'Current compositions'
        if newer:status+=' · newer revision available; pinned values retained'
        self.status.setText(f'{status} · {len(rows)} shown')
        self._selection()

    def _clear_selection(self):
        self._chosen.clear()
        with QtCore.QSignalBlocker(self.table):self.table.clearSelection()
        self._resolve()

    def _selection(self,*_):
        visible={self.table.topLevelItem(i).data(0,QtCore.Qt.ItemDataRole.UserRole)['revision_id'] for i in range(self.table.topLevelItemCount())}
        self._chosen={k:v for k,v in self._chosen.items() if k not in visible}
        self._chosen.update({r['revision_id']:r for r in (item.data(0,QtCore.Qt.ItemDataRole.UserRole) for item in self.table.selectedItems())})
        self._resolve()

    def _resolve(self):
        try:
            rows=list(self._chosen.values())
            self.composition=MeasuredCommonPb(pinned_records(rows),combine='single' if len(rows)==1 else 'weighted_mean',extra_rel_1s_pct=self.extra.value())
            r=self.composition.resolved
            value,sigma=self.composition.anchor()
            self.resolved.setText(f'206/204 {r["r64"]:.7g} · 207/204 {r["r74"]:.7g} · 208/204 {r["r84"]:.7g}\n'
                f'Anchor 207/206 {value:.7g} ± {sigma:.3g} (1σ) · n={r["n"]} · composition MSWD {r["mswd"] if r["mswd"] is not None else "—"} · anchor overdispersion {r["overdispersion_76"]:.3g} · relative composition overdispersion {r["overdispersion_rel"]:.3g}')
            self.buttons.button(QtWidgets.QDialogButtonBox.StandardButton.Ok).setEnabled(True)
        except (ValueError,KeyError,NotImplementedError) as error:
            self.composition=None;self.resolved.setText(str(error))
            self.buttons.button(QtWidgets.QDialogButtonBox.StandardButton.Ok).setEnabled(False)

    def accept(self):
        if db.stored_token(self.reader.server) != self.reader.account:
            self.status.setText('The Studio account changed. Reopen measured common Pb.')
            return
        if self.composition is not None:
            super().accept()


class CommonPbAnchorControls(QtWidgets.QWidget):
    """Shared anchor controls with pinned composition provenance."""
    changed=QtCore.Signal()

    def __init__(self,server,*,parent=None,sample='',mineral=''):
        super().__init__(parent)
        self.server=server;self.sample=sample;self.mineral=mineral;self.measured=None
        form=QtWidgets.QFormLayout(self);form.setContentsMargins(0,0,0,0)
        self.kind=QtWidgets.QComboBox()
        for label,key in [('None','none'),('Assigned common Pb','common_pb'),('Measured common Pb','measured'),('Stacey–Kramers','stacey_kramers'),('Age (Ma)','age')]:self.kind.addItem(label,key)
        self.value=QtWidgets.QDoubleSpinBox();self.value.setDecimals(8);self.value.setRange(0,10000);self.value.setValue(.85)
        self.sigma=QtWidgets.QDoubleSpinBox();self.sigma.setDecimals(8);self.sigma.setRange(0,10000)
        self.pick=QtWidgets.QPushButton('Choose measured common Pb…')
        self.summary=QtWidgets.QLabel();self.summary.setWordWrap(True)
        self.summary.setTextFormat(QtCore.Qt.TextFormat.PlainText)
        form.addRow('Anchor',self.kind);form.addRow('Value',self.value);form.addRow('± 1σ',self.sigma)
        form.addRow(self.pick);form.addRow(self.summary)
        self.pick.clicked.connect(self.choose)
        self.kind.currentIndexChanged.connect(self._changed)
        self.value.valueChanged.connect(self.changed);self.sigma.valueChanged.connect(self.changed)
        self._changed()

    def _changed(self,*_):
        kind=self.kind.currentData()
        self.value.setEnabled(kind in {'common_pb','age'});self.sigma.setEnabled(kind in {'common_pb','age'})
        self.pick.setVisible(kind=='measured');self.summary.setVisible(kind=='measured')
        self.changed.emit()

    def set_measured(self,value):
        self.measured=MeasuredCommonPb.from_dict(value).to_dict()
        m=MeasuredCommonPb.from_dict(self.measured);v,s=m.anchor()
        with QtCore.QSignalBlocker(self.value), QtCore.QSignalBlocker(self.sigma):
            self.value.setValue(v);self.sigma.setValue(s)
        self.summary.setText(f'207/206 {v:.7g} ± {s:.3g} (1σ) · {len(m.records)} pinned revision(s)')
        self.summary.setToolTip('\n'.join(r['revision_id'] for r in m.records))
        self.kind.setCurrentIndex(self.kind.findData('measured'));self.changed.emit()

    def choose(self):
        server=self.server() if callable(self.server) else self.server
        dialog=MeasuredCommonPbDialog(server,sample=self.sample,mineral=self.mineral,pinned=self.measured,parent=self)
        if dialog.exec()==QtWidgets.QDialog.DialogCode.Accepted:
            self.set_measured(dialog.composition.to_dict())

    def anchor(self):
        from UPbRPy.regression import Anchor
        kind=self.kind.currentData()
        if kind=='measured':
            if not self.measured:raise ValueError('Choose measured common Pb before fitting.')
            value,sigma=MeasuredCommonPb.from_dict(self.measured).anchor()
            return Anchor('common_pb',value,sigma)
        return Anchor(kind,self.value.value(),self.sigma.value())

    def provenance(self):
        return deepcopy(self.measured) if self.kind.currentData()=='measured' else None


class CommonPbSourceControls(QtWidgets.QWidget):
    """Session source selector; assigned values and measured snapshots persist."""
    changed=QtCore.Signal()

    def __init__(self,server,*,parent=None):
        super().__init__(parent)
        self.server=server;self.measured=None;self.sample='';self.mineral=''
        form=QtWidgets.QFormLayout(self);form.setContentsMargins(0,0,0,0)
        self.source=QtWidgets.QComboBox()
        for label,key in [('None','none'),('Stacey–Kramers','stacey_kramers'),('Assigned','assigned'),('Measured','measured')]:self.source.addItem(label,key)
        self.source.setCurrentIndex(1)
        form.addRow('Initial Pb',self.source)
        form.setRowWrapPolicy(QtWidgets.QFormLayout.RowWrapPolicy.WrapLongRows)
        self.assigned=QtWidgets.QWidget();assigned_form=QtWidgets.QFormLayout(self.assigned);assigned_form.setContentsMargins(0,0,0,0)
        self.ratios=[];self.errors=[]
        for label,value in [('206/204',18.2),('207/204',15.4),('208/204',38.1)]:
            row=QtWidgets.QHBoxLayout();v=QtWidgets.QDoubleSpinBox();v.setDecimals(6);v.setRange(.000001,1000);v.setValue(value)
            e=QtWidgets.QDoubleSpinBox();e.setDecimals(6);e.setRange(0,1000);e.setPrefix('± ');e.setSuffix(' (1σ)')
            row.addWidget(v);row.addWidget(e);assigned_form.addRow(label,row);self.ratios.append(v);self.errors.append(e)
            v.valueChanged.connect(self.changed);e.valueChanged.connect(self.changed)
        form.addRow(self.assigned)
        self.pick=QtWidgets.QPushButton('Choose measured common Pb…');form.addRow(self.pick)
        self.summary=QtWidgets.QLabel();self.summary.setWordWrap(True);self.summary.setTextFormat(QtCore.Qt.TextFormat.PlainText);form.addRow(self.summary)
        self.pick.clicked.connect(self.choose);self.source.currentIndexChanged.connect(self._changed);self._changed()

    def _changed(self,*_):
        source=self.source.currentData();self.assigned.setVisible(source=='assigned');self.pick.setVisible(source=='measured');self.summary.setVisible(source=='measured')
        self.changed.emit()

    def choose(self):
        server=self.server() if callable(self.server) else self.server
        sample,mineral=self.sample,self.mineral
        try:
            server,sample,mineral=studio_context(self)
        except ValueError:
            pass
        dialog=MeasuredCommonPbDialog(server,sample=sample,mineral=mineral,pinned=self.measured,parent=self)
        if dialog.exec()==QtWidgets.QDialog.DialogCode.Accepted:self.set_measured(dialog.composition.to_dict())

    def set_measured(self,value):
        self.measured=MeasuredCommonPb.from_dict(value).to_dict()
        m=MeasuredCommonPb.from_dict(self.measured);v,s=m.anchor()
        self.summary.setText(f'207/206 {v:.7g} ± {s:.3g} (1σ) · {len(m.records)} pinned revision(s)')
        self.summary.setToolTip('\n'.join(r['revision_id'] for r in m.records))
        self.source.setCurrentIndex(self.source.findData('measured'));self.changed.emit()

    def options(self):
        source=self.source.currentData()
        if source=='measured':
            if self.measured is None:raise ValueError('Choose a measured composition.')
            return dict(common_pb_model='measured',measured_common_pb=deepcopy(self.measured))
        if source=='assigned':
            a,b,c=(v.value() for v in self.ratios);sa,sb,sc=(v.value() for v in self.errors)
            return dict(common_pb_model=None,common_pb206_pb204=a,common_pb207_pb204=b,common_pb208_pb204=c,
                        common_pb206_pb204_1s=sa,common_pb207_pb204_1s=sb,common_pb208_pb204_1s=sc,
                        common_pb207_pb206=b/a,common_pb206_pb208=a/c,
                        common_pb207_pb206_1s=((sb/a)**2+(b*sa/a**2)**2)**.5,
                        common_pb206_pb208_1s=((sa/c)**2+(a*sc/c**2)**2)**.5)
        return dict(common_pb_model=source)

    def restore(self,options):
        source=options.get('common_pb_model','stacey_kramers')
        with QtCore.QSignalBlocker(self):
            if source=='measured':self.set_measured(options['measured_common_pb'])
            elif source is None:
                for key,v,e in zip(('206','207','208'),self.ratios,self.errors):
                    value=options.get(f'common_pb{key}_pb204')
                    if isinstance(value,(int,float)):v.setValue(value)
                    e.setValue(options.get(f'common_pb{key}_pb204_1s',0.))
                self.source.setCurrentIndex(self.source.findData('assigned'))
            else:self.source.setCurrentIndex(max(0,self.source.findData(source)))
        self._changed()


def studio_context(widget):
    """Find the owning session's server/sample/mineral for shared fit pickers."""
    owner=widget
    while owner is not None:
        if hasattr(owner,'session') and callable(getattr(owner,'database',None)):
            from GUI.laser_upload import upload_server
            session=owner.session
            sample=''
            if 'sample' in session.experiment and not session.experiment.empty:
                frame=session.experiment
                if session.selected_spot and 'spot_names' in frame:
                    selected=frame.loc[frame.spot_names==session.selected_spot]
                    if not selected.empty:frame=selected
                sample=str(frame.iloc[0]['sample'])
            return upload_server(owner),sample,session.workflow_key
        owner=owner.parentWidget()
    raise ValueError('Open this picker from a Studio session connected to UPbDB.')
