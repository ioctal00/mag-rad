import importlib.util
import json
from pathlib import Path


spec=importlib.util.spec_from_file_location('audit',Path(__file__).parents[1]/'scripts/audit_tir_redundancy.py')
audit=importlib.util.module_from_spec(spec)
spec.loader.exec_module(audit)


def test_valid_json_repetition_is_not_duplicate_measurement_identity():
    rows=[{'operator_id':oid,'metric':'temp','category':'measurements','sources':'["plan"]',
           'unit':'blocks','value':'0','availability':'observed'} for oid in ['a','b']]
    result=audit.audit_tables({'measurements':rows})
    assert result['duplicate_keys']['measurements']==0
    assert result['measurement_definition_variants']==1
    assert result['json_columns'][0]['cells']==2
    assert result['json_columns'][0]['distinct_values']==1


def test_duplicate_keys_and_invalid_json_are_reported():
    r={'operator_id':'a','metric':'temp','category':'measurements','sources':'[invalid]'}
    result=audit.audit_tables({'measurements':[r,r]})
    assert result['duplicate_keys']['measurements']==1
    assert result['invalid_json']==[{'table':'measurements','field':'sources'}]


def test_provenance_contradiction_is_not_silently_deduplicated():
    result=audit.audit_tables({'transfers':[{'boundary_id':'x','source':'{}','target':'{}',
        'measurements':'{"bytes":1}', 'provenance':json.dumps({'dimensions':{'bytes':2},'source':{},'target':{}})}]})
    assert result['projection_mismatches']==[{'type':'transfer_measurements','id':'x'}]
    assert result['verified_redundancy']['transfer_source_duplicated_in_provenance']==1


def test_double_encoding_is_distinct_from_csv_escaping():
    encoded=json.dumps(json.dumps({'scope':'local'}))
    result=audit.audit_tables({'other':[{'attributes':encoded}]})
    assert result['double_encoded_json']==[{'table':'other','field':'attributes'}]
    result=audit.audit_tables({'other':[{'attributes':json.dumps({'scope':'local'})}]})
    assert result['double_encoded_json']==[]
