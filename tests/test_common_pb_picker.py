"""Shared measured-Pb picker, source persistence and bounded cached reads."""
from copy import deepcopy
import json
import time
from types import SimpleNamespace

import pytest
from PySide6 import QtCore, QtWidgets
from GUI.common_pb_picker import (CompositionReader, MeasuredCommonPbDialog,
    CommonPbAnchorControls, CommonPbSourceControls)
from GUI.state import ReductionSession
from UPbRPy.integration import upbdb as db
from UPbRPy.common_pb_measured import MeasuredCommonPb
from test_common_pb_measured import record


@pytest.fixture(scope='module')
def app():
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


def rows(n):
    return [{**record(),'revision_id':f'synthetic-{i}','label':f'Synthetic composition {i}',
        'sample_name':'Synthetic sample','mineral':'apatite','leach_step':f'L{i%8}',
        'leach_step_ordinal':i%8,'created_at':f'2026-11-{1+i%28:02}T00:00:00Z','is_current':True}
        for i in range(n)]


@pytest.fixture
def account(monkeypatch):
    state=['invented-account-token']
    monkeypatch.setattr(db,'stored_token',lambda _server:state[0])
    db._tims_responses.clear()
    yield state
    db._tims_responses.clear()


def test_paging_etag_offline_and_account_scope(account,monkeypatch):
    requests=[]
    items=rows(200)
    def request(method,server,path,**kwargs):
        requests.append(kwargs)
        params=kwargs['params'];second=params.get('after')=='next'
        if kwargs['headers'].get('If-None-Match'):
            return SimpleNamespace(status_code=304)
        return SimpleNamespace(status_code=200,headers={'ETag':'synthetic-v1',**({} if second else {'X-Next-Cursor':'next'})},
            payload={'items':items[100:] if second else items[:100]})
    monkeypatch.setattr(db,'_request',request)
    monkeypatch.setattr(db,'_json',lambda response,*_:response.payload)
    reader=CompositionReader('https://synthetic.invalid',sample='Synthetic sample',mineral='apatite')
    first=reader.page();assert len(first['records'])==100 and first['cursor']=='next'
    second=reader.page(more=True);assert len(second['records'])==200 and second['cursor'] is None
    assert reader.requests==2
    fresh=reader.page();assert len(fresh['records'])==100
    assert requests[-1]['headers']['If-None-Match']=='synthetic-v1'
    assert requests[-1]['params']['limit']==100
    monkeypatch.setattr(db,'_request',lambda *_a,**_kw: (_ for _ in ()).throw(db.ConnectionFailed('offline')))
    offline=reader.page();assert offline['offline'] and offline['records']==first['records']
    account[0]='another-invented-account'
    with pytest.raises(db.AuthenticationRequired):reader.page()
    other=CompositionReader('https://synthetic.invalid')
    with pytest.raises(db.ConnectionFailed):other.page()


def test_signout_clears_composition_cache(account,monkeypatch):
    server='https://synthetic.invalid'
    key=(server,account[0],'tims/pb-compositions',(('limit',100),))
    db._tims_responses[key]=('v1',{'items':rows(1)},None)
    monkeypatch.setattr(db._token_store,'delete',lambda _:None)
    db.forget_token(server)
    assert key not in db._tims_responses


def test_http_errors_retain_status_excerpt(account,monkeypatch):
    def fail(*_a,**_k):raise db.DatabaseError('Denied',status=403,details='synthetic reply excerpt')
    monkeypatch.setattr(db,'_tims_read',fail)
    with pytest.raises(db.DatabaseError,match='HTTP 403.*synthetic reply excerpt'):
        CompositionReader('https://synthetic.invalid').page()


def test_thousands_progressive_first_page_no_row_requests(account,monkeypatch,tmp_path):
    data=rows(5000);calls=[]
    def read(server,path,params):
        calls.append((path,deepcopy(params)))
        offset=int(params.get('after','0'))
        return {'items':data[offset:offset+100]},str(offset+100) if offset+100<len(data) else None
    monkeypatch.setattr(db,'_tims_read',read)
    reader=CompositionReader('https://synthetic.invalid')
    start=time.perf_counter();first=reader.page();first_time=time.perf_counter()-start
    assert len(first['records'])==100 and len(calls)==1
    start=time.perf_counter()
    while reader.cursor:reader.page(more=True)
    all_time=time.perf_counter()-start
    assert len(reader.records)==5000 and len(calls)==50
    assert all(path=='tims/pb-compositions' and params['limit']==100 for path,params in calls)
    metrics=dict(rows=5000,first_page_requests=1,total_requests=50,first_page_seconds=first_time,remaining_pages_seconds=all_time)
    (tmp_path/'metrics.json').write_text(json.dumps(metrics))
    print('MEASURED_PB_PERFORMANCE',json.dumps(metrics))


def test_picker_defaults_pins_and_offline(app,account,monkeypatch):
    monkeypatch.setattr(MeasuredCommonPbDialog,'load',lambda self,**kw:None)
    data=rows(4)
    data[0].update(mineral='zircon',leach_step_ordinal=12)
    data[1].update(leach_step_ordinal=3)
    data[2].update(leach_step_ordinal=7)
    data[3].update(leach_step_ordinal=None)
    dialog=MeasuredCommonPbDialog('https://synthetic.invalid',sample='Synthetic sample',mineral='apatite')
    dialog.reader.records=data
    dialog._published(dict(records=data,cursor='next',offline=True,requests=1,seconds=.001))
    assert dialog.table.selectedItems()[0].data(0,QtCore.Qt.ItemDataRole.UserRole)['revision_id']==data[2]['revision_id']
    assert 'Offline' in dialog.status.text() and dialog.more.isEnabled()
    assert dialog.composition.records[0]['revision_id']==data[2]['revision_id']
    assert dialog.size().width()<=1280 and dialog.size().height()<=800
    pinned=dialog.composition.to_dict()
    dialog.close()
    restored=MeasuredCommonPbDialog('https://synthetic.invalid',pinned=pinned)
    assert restored.composition.to_dict()==pinned
    old={**data[2],'is_current':False,'superseded_by':'newer-invented-revision'}
    restored._published(dict(records=[old],cursor=None,offline=False,requests=1,seconds=.001))
    assert 'newer revision available' in restored.status.text()
    assert restored.composition.to_dict()==pinned
    restored.close()


def test_source_and_anchor_config_roundtrip(app):
    from UPbRPy.pipeline import PipelineConfig,pipeline_config_from_dict
    m=MeasuredCommonPb([record()]).to_dict()
    source=CommonPbSourceControls('https://synthetic.invalid');source.set_measured(m)
    config=PipelineConfig(common_pb_options=source.options())
    restored=pipeline_config_from_dict(json.loads(json.dumps(config.to_dict())))
    source2=CommonPbSourceControls('https://synthetic.invalid');source2.restore(restored.common_pb_options)
    assert source2.options()==source.options()
    anchor=CommonPbAnchorControls('https://synthetic.invalid');anchor.set_measured(m)
    assert anchor.anchor().value==pytest.approx(15.4/18.2)
    assert anchor.anchor().sigma>0
    assert anchor.value.value()==pytest.approx(anchor.anchor().value,abs=1e-8)
    assert anchor.sigma.value()==pytest.approx(anchor.anchor().sigma,abs=1e-8)
    assert anchor.provenance()==m
    anchor.kind.setCurrentIndex(0);assert anchor.provenance() is None
    source.close();source2.close();anchor.close()


def test_actual_pipeline_and_footnotes_use_measured_options(monkeypatch):
    from dataclasses import replace
    import pandas as pd
    from test_common_pb_measured import legacy
    from test_export_table import synthetic_pipeline
    from UPbRPy.pipeline import PipelineStage
    from UPbRPy.export_table import build_export_table,build_footnotes
    m=MeasuredCommonPb([record()]).to_dict()
    p=synthetic_pipeline()
    p.config=replace(p.config,common_pb_options={'common_pb_model':'measured','measured_common_pb':m},decision=replace(p.config.decision,common_pb_method='207'))
    table=build_export_table(p)
    text=' '.join(n.text for n in build_footnotes(table,p))
    assert 'measured compositions' in text and 'revision-a' in text and 'Synthetic L4' in text
    p.cache.invalidate(PipelineStage.FINALIZE)
    frame=pd.DataFrame(legacy()['input']);frame['sample']='Synthetic';frame['spot_name']=['Synthetic_1','Synthetic_2']
    monkeypatch.setattr(p,'run_spot_means',lambda:frame)
    monkeypatch.setattr(p,'run_session',lambda:{'plateau_corrected':None})
    monkeypatch.setattr(p,'run_baseline',lambda:None)
    result=p.run_finalize()
    assert result.parallel_results.attrs['measured_common_pb']==m
    assert '207Pb_corrected_age' in result.parallel_results


def test_saved_project_and_session_restore_keep_pinned_values(tmp_path,monkeypatch):
    from dataclasses import replace
    import GUI.services as services
    from test_project import example_pipeline
    from UPbRPy.project import write_reduction_project,read_reduction_project
    from GUI.workflows import get_workflow_preset
    raw=tmp_path/'raw';raw.mkdir();(raw/'MAD_1.csv').write_text('Time,44Ca\n0,1\n')
    library=tmp_path/'library.toml';library.write_text('format_version = 1\n')
    p=example_pipeline(raw,library)
    m=MeasuredCommonPb([record()]).to_dict()
    p.config=replace(p.config,common_pb_options={'common_pb_model':'measured','measured_common_pb':m})
    path=write_reduction_project(p,tmp_path/'synthetic.upbr')
    assert read_reduction_project(path)['pipeline']['config']['common_pb_options']['measured_common_pb']==m
    monkeypatch.setattr(services,'load_session',lambda *_a,**_kw:ReductionSession(directory=str(raw),experiment=p.experiment.copy(),total_data=p.total_data.copy(),channels=['44Ca'],primary_channel='44Ca',workflow_key='apatite'))
    monkeypatch.setattr(services,'load_standard_archive_from_path',lambda _path:services.current_standard_archive())
    restored=services.restore_session_from_project(path).session
    assert restored.common_pb_options['measured_common_pb']==m
    assert services.pipeline_config_from_session(restored,get_workflow_preset('apatite')).common_pb_options['measured_common_pb']==m


def test_review_anchor_record_and_settings_retain_pin(app):
    from GUI.widgets import ResultsTableWidget
    from GUI.theme import THEMES
    from test_review_calculation_fits import frame,fit,wait_for
    f=frame();w=ResultsTableWidget();w.apply_theme(THEMES['light'])
    w.show_results(SimpleNamespace(parallel_results=f,selected_results=f.copy()))
    w.show_all();w.resize(1100,700);w.show();app.processEvents()
    m=MeasuredCommonPb([record()]).to_dict()
    panel=w.fit_panels['spot'];panel.set_measured_common_pb(m)
    assert panel.settings()['measured_common_pb']==m
    panel=fit(app,w,'spot',resamples=4)
    wait_for(app,lambda:not panel._workers)
    assert panel.records and all(r['measured_common_pb']==m for r in panel.records)
    scopes=panel._scopes()
    assert scopes[0]['kwargs']['anchor'].kind=='common_pb'
    assert scopes[0]['kwargs']['anchor'].value==pytest.approx(15.4/18.2)
    saved=json.loads(json.dumps(panel.settings()))
    panel.restore_settings(saved)
    assert panel.settings()['measured_common_pb']==m
    panel.fit_button.setChecked(False);w.close();app.processEvents()


def test_compilation_measured_anchor_controls_and_record(app,account,monkeypatch):
    from GUI.compilation_view import CompilationView
    from GUI.compilation import Dataset
    from GUI.database import DatabaseLinks
    from test_compilation import ref,spot
    links=DatabaseLinks(open_bundle=lambda _:None,open_project=lambda _:None,parent_widget=lambda:None)
    monkeypatch.setattr(links,'run',lambda function,done,**kw:done(function()))
    view=CompilationView(links,'https://synthetic.invalid','invented-compilation')
    dataset=Dataset(ref())
    for i,x in enumerate([1.1,1.8,2.7,3.9,5.1]):
        y=15.4/18.2-.12*x+.002*(i%2)
        dataset.add(spot(str(i),**{'206Pb/238U':1/x,'207Pb/235U':y*137.818/x,'207Pb/206Pb':y,
            '206Pb/238U_2e':.02/x,'207Pb/235U_2e':.02*y*137.818/x,'207Pb/206Pb_2e':.02*y,'238U/206Pb':x,'238U/206Pb_2e':.02*x,'tw_rho':.25}))
    view.reader.datasets=[dataset]
    view.opened({'name':'Synthetic','spec':{'display':{'diagram':'tera_wasserburg','uncertainty_level':'internal'}}})
    m=MeasuredCommonPb([record()]).to_dict();view.anchor_controls.set_measured(m)
    view.pool('concordia')
    assert view.last_fit_record['measured_common_pb']==m
    assert 'revision-a' in view.readout.toPlainText()
    assert view.minimumSizeHint().width()<=1280 and view.minimumSizeHint().height()<=800
    view.close();app.processEvents()


def test_transport_gzip_timeouts_and_revalidation_cost(account,monkeypatch):
    """Exercise the existing transport without optional requests/urllib3 installs."""
    calls=[];data={'items':rows(100)};size=len(json.dumps(data).encode())
    class Response:
        def __init__(self,status,payload):
            self.status_code=status;self.headers={'ETag':'invented-composition-etag'}
            self.text=json.dumps(payload);self.payload=payload
        def json(self):return self.payload
    def request(method,url,**kwargs):
        calls.append((method,url,deepcopy(kwargs)))
        return Response(304,None) if kwargs['headers'].get('If-None-Match') else Response(200,data)
    transport=SimpleNamespace(request=request,exceptions=SimpleNamespace(Timeout=TimeoutError,RequestException=ConnectionError))
    monkeypatch.setattr(db,'_requests',lambda:transport)
    r=CompositionReader('https://synthetic.invalid')
    start=time.perf_counter();first=r.page();before=time.perf_counter()-start
    start=time.perf_counter();again=r.page();after=time.perf_counter()-start
    assert first['records']==again['records'] and len(calls)==2
    for method,url,kw in calls:
        assert method=='GET' and url.endswith('/v1/tims/pb-compositions')
        assert kw['headers']['Accept-Encoding']=='gzip'
        assert kw['timeout']==(db.CONNECT_TIMEOUT,db.READ_TIMEOUT)
        assert kw['headers']['Authorization']=='Bearer invented-account-token'
    assert calls[-1][2]['headers']['If-None-Match']=='invented-composition-etag'
    metrics=dict(rows=100,before_requests=1,after_requests=1,before_payload_bytes=size,after_payload_bytes=0,before_seconds=before,after_seconds=after)
    print('MEASURED_PB_REVALIDATION',json.dumps(metrics))
    with open('/tmp/upbrpy-commonpb-revalidation-metrics.json','w') as stream:json.dump(metrics,stream,indent=2)


def test_load_more_preserves_existing_items_and_scroll(app,account,monkeypatch):
    monkeypatch.setattr(MeasuredCommonPbDialog,'load',lambda self,**kw:None)
    dialog=MeasuredCommonPbDialog('https://synthetic.invalid',mineral='apatite')
    data=rows(200)
    dialog._published(dict(records=data[:100],cursor='next',offline=False,requests=1,seconds=.001))
    dialog.show();app.processEvents()
    original=dialog.table.topLevelItem(20)
    dialog.table.setCurrentItem(original,0,QtCore.QItemSelectionModel.SelectionFlag.NoUpdate)
    dialog.table.scrollToItem(original);app.processEvents()
    scroll=dialog.table.verticalScrollBar().value()
    dialog._published(dict(records=data,cursor=None,offline=False,requests=2,seconds=.002))
    assert dialog.table.topLevelItem(20) is original
    assert dialog.table.currentItem() is original
    assert dialog.table.verticalScrollBar().value()==scroll
    dialog.close();app.processEvents()
