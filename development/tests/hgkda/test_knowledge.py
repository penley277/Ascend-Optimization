"""Verify knowledge admission/deduplication without promoting missing evidence to success."""
import copy
import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from hgkda.curation import organize, retrieve
from hgkda.context import knowledge
from hgkda.knowledge_build import build, default_root, validate_inputs, validate_links


class KnowledgeTests(unittest.TestCase):
    def test_performance_failure_requires_matching_score_source_and_scope(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp);source='import triton\n@triton.jit\ndef k():\n    pass\n'
            digest=hashlib.sha256(source.encode()).hexdigest()
            (root/'candidate.py').write_bytes(source.encode())
            values={'result.json':dict(status='PASSED',num_passed=1,num_workloads=1,geo_mean=.75),
                'request.json':dict(implementation=dict(sources=[dict(content=source)])),
                'review.json':dict(source_sha256=digest,status='reviewed_strict_triton',all_branches_reviewed=True,dependencies_reviewed=True),
                'feedback.json':dict(schema_version='hgkda.result/v1',status='completed',result=dict(geo_mean=.75,threshold=.8,decision='continue_optimization',accepted=False))}
            for name,value in values.items():(root/name).write_text(json.dumps(value))
            sha=lambda name:hashlib.sha256((root/name).read_bytes()).hexdigest()
            values['feedback.json']['inputs']=[dict(sha256=digest),dict(sha256=sha('result.json'))]
            (root/'feedback.json').write_text(json.dumps(values['feedback.json']))
            record=dict(id='failed',operator_type='pointwise',action_id='prefetch',
                scope=dict(operator='log10_',performance_threshold=.8),summary='Correctness passed but performance missed the threshold',status='observed_failure',
                evidence=dict(source='candidate.py',source_sha256=digest,formal_result='result.json',formal_result_sha256=sha('result.json'),
                    formal_request='request.json',backend_review='review.json',backend_review_sha256=sha('review.json'),
                    performance_feedback=dict(path='feedback.json',sha256=sha('feedback.json'))))
            self.assertEqual(organize([record],root=root)['active'][0]['status'],'observed_failure')
            invalid=copy.deepcopy(record);invalid['scope']['performance_threshold']=.9
            self.assertEqual(organize([invalid],root=root)['active'][0]['status'],'draft')
            values['feedback.json']['inputs'][0]['sha256']='wrong'
            (root/'feedback.json').write_text(json.dumps(values['feedback.json']))
            record['evidence']['performance_feedback']['sha256']=sha('feedback.json')
            self.assertEqual(organize([record],root=root)['active'][0]['status'],'draft')

    def test_missing_evidence_downgrades_validation(self):
        record={'id':'sample','operator_type':'pointwise','action_id':'tile',
                'scope':{'operator':'expm1_'},'summary':'Pending tile-change verification',
                'status':'validated','evidence':{'source':'missing.py','formal_result':'missing.json'}}
        with tempfile.TemporaryDirectory() as temp:
            index=organize([record],root=Path(temp))
            self.assertEqual(index['active'][0]['status'],'draft')
            result=retrieve(index,'pointwise',{'operator':'expm1_'})
            self.assertEqual(result['records'],[])

    def test_dedup_keeps_history(self):
        first={'id':'old','operator_type':'pointwise','action_id':'tile','scope':{'operator':'expm1_'},
               'summary':'Historical unverified hypothesis','status':'draft','evidence':{'note':'unverified'},'updated_at':'2026-11-01'}
        latest=copy.deepcopy(first);latest.update(id='new',updated_at='2026-11-03')
        result=organize([first,latest])
        self.assertEqual(result['active'][0]['id'],'new')
        self.assertEqual(result['superseded'][0]['id'],'old')


    def test_knowledge_tree_is_generated_and_consistent(self):
        root = default_root()
        self.assertEqual(validate_inputs(root), [])
        outputs = build(root)
        self.assertEqual(validate_links(root, outputs), [])
        for relative, expected in outputs.items():
            self.assertEqual((root / relative).read_text(encoding="utf8"), expected, relative)
        index = json.loads((root / "index.json").read_text(encoding="utf8"))
        self.assertEqual(index["schema"], "hgkda.knowledge-index/v1")
        ids = [entry["id"] for entry in index["entries"]]
        self.assertEqual(len(ids), len(set(ids)))
        kinds = {entry["kind"] for entry in index["entries"]}
        self.assertEqual(kinds, {"normative", "backend", "mechanism", "operator"})
        for entry in index["entries"]:
            path = root / entry["path"]
            self.assertTrue(path.is_file(), entry["path"])
            self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), entry["sha256"])
        legacy = root / "mechanisms/legacy/mechanisms.json"
        manifest = json.loads((root / "migration-manifest.json").read_text(encoding="utf8"))
        self.assertEqual(hashlib.sha256(legacy.read_bytes()).hexdigest(),
                         manifest["original_mechanisms_sha256"])
        mechanisms = json.loads((root / "mechanisms.json").read_text(encoding="utf8"))
        files = [path for path in (root / "mechanisms").glob("*/*.json")
                 if path.parent.name != "legacy"]
        self.assertEqual(len(mechanisms["records"]), 12)
        self.assertEqual(len(files), 12)
        result = knowledge("log10_")
        self.assertEqual(result["index"]["schema"], "hgkda.knowledge-index/v1")
        self.assertTrue(all(document["id"].startswith("normative/") for document in result["documents"]))

    def test_validation_rejects_invalid_records_and_links(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            mechanism = root / "mechanisms/pointwise/demo.json"
            mechanism.parent.mkdir(parents=True)
            record = {
                "id": "demo", "title": "Demo", "operators": ["demo"], "types": ["pointwise"],
                "status": "bogus", "signal": "signal", "mechanism": "mechanism",
                "action": "action", "constraints": ["constraint"], "source_sha256": "0" * 64,
            }
            mechanism.write_text(json.dumps(record), encoding="utf8")
            (root / "mechanisms/order.json").write_text(
                json.dumps({"schema": "hgkda.mechanism-order/v1", "ids": ["other"]}), encoding="utf8")
            errors = validate_inputs(root)
            self.assertTrue(any("status" in error for error in errors), errors)
            self.assertTrue(any("order.json" in error and "missing ids demo" in error
                                for error in errors), errors)
            record["superseded_by"] = "absent"
            mechanism.write_text(json.dumps(record), encoding="utf8")
            errors = validate_inputs(root)
            self.assertTrue(any("superseded_by unknown id" in error for error in errors), errors)
            links = validate_links(root, {
                "operators/demo.md": "[missing](../mechanisms/missing.json)\n",
                "operators/ok.md": "[demo](../mechanisms/pointwise/demo.json)\n",
            })
            self.assertEqual(len(links), 1, links)
            self.assertIn("broken link", links[0])

    def test_operator_knowledge_is_scoped(self):
        result=knowledge('expm1_')
        self.assertEqual(result['operator_type'],'pointwise')
        self.assertEqual([r['id'] for r in result['mechanisms'] if r['match']=='operator'],['expm1-precision-buffer'])
        self.assertTrue(all(r['source_sha256'] for r in result['mechanisms']))

    def test_type_transfer_is_explicit_and_keeps_provenance(self):
        result=knowledge('negative_')
        transferable=[r for r in result['mechanisms'] if r['match']=='explicit_type_transfer']
        self.assertTrue(transferable)
        self.assertTrue(all(r['transferable_by_type'] for r in transferable))
        self.assertTrue(all(r['operators']==['selu_'] for r in transferable))


if __name__=='__main__':unittest.main()
