"""Below-threshold performance must continue optimization and include small cases that reduce the aggregate score."""
import copy
import math
import unittest

from hgkda.feedback import performance_feedback


def fixture():
    specs=[
        ('fp16-small','float16',[1024],0.4),
        ('fp16-3','float16',[4096,4096],0.9),
        ('fp32-small','float32',[2048],0.5),
        ('fp32-7','float32',[4096,4096],0.85),
        ('bf16-small','bfloat16',[512],0.45),
        ('bf16-111','bfloat16',[4096,4096],0.8)]
    cases=[dict(name=name,inputs=dict(spec=dict(dtype=dtype,shape=shape))) for name,dtype,shape,_ in specs]
    rows=[dict(uuid=name,phase='timing',speedup=speedup,latency_ms=100*speedup,reference_latency_ms=100.0)
          for name,_,_,speedup in specs]
    geo=math.exp(sum(math.log(row['speedup']) for row in rows)/len(rows))
    result=dict(status='PASSED',num_passed=len(specs),num_workloads=len(specs),is_hack=False,
                geo_mean=geo,per_workload=rows)
    return result,cases


class FeedbackTests(unittest.TestCase):
    def test_correctness_pass_is_not_optimization_stop(self):
        result,cases=fixture()
        report=performance_feedback(result,cases,checks_passed=True)
        self.assertEqual(report['decision'],'continue_optimization')
        self.assertFalse(report['accepted'])
        self.assertEqual(len(report['selected_cases']),6)
        self.assertEqual({r['elements'] for r in report['selected_cases'] if r['case'].endswith(('3','7','11'))},{4096*4096})
        self.assertLess(report['ranked_cases'][0]['elements'],4096*4096)

    def test_score_threshold_and_checks_both_required(self):
        result,cases=fixture()
        report=performance_feedback(result,cases,threshold=.1,checks_passed=False)
        self.assertEqual(report['decision'],'complete_supplementary')
        self.assertEqual(performance_feedback(result,cases,threshold=.1,checks_passed=True)['decision'],'target_met')

    def test_contract_mismatch_rejected(self):
        result,cases=fixture()
        with self.assertRaises(ValueError):performance_feedback(result,cases[:-1])
        failed=copy.deepcopy(result);failed['status']='RUNTIME_ERROR'
        self.assertEqual(performance_feedback(failed,cases)['decision'],'repair_correctness_or_runtime')


if __name__=='__main__':unittest.main()
