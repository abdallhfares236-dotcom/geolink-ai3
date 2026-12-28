import unittest
from scripts.evaluate_qdrant_candidate import dataset, exact_top_k, normalize, percentile, recall_at_k

class CandidateEvaluationTests(unittest.TestCase):
    def test_dataset_is_deterministic_and_unit_normalized(self):
        a=dataset(); b=dataset(); self.assertEqual(a,b)
        vectors,tenants,queries,qtenants=a
        self.assertEqual((len(vectors),len(queries)),(1024,32))
        self.assertEqual(set(tenants),{0,1,2,3})
        self.assertTrue(all(abs(sum(x*x for x in v)-1)<1e-9 for v in vectors))
        self.assertEqual(len(qtenants),len(queries))
    def test_exact_search_respects_tenant(self):
        vectors,tenants,queries,qtenants=dataset()
        ids=exact_top_k(vectors,tenants,queries[0],qtenants[0],5)
        self.assertEqual(len(ids),5)
        self.assertTrue(all(tenants[i]==qtenants[0] for i in ids))
    def test_recall(self):
        self.assertEqual(recall_at_k([1,2,3,4],[2,3,4,5]),.75)
        self.assertEqual(recall_at_k([],[]),1.0)
    def test_nearest_rank_percentile(self):
        self.assertEqual(percentile([5,1,4,2,3],.5),3)
        self.assertEqual(percentile([5,1,4,2,3],.95),5)
    def test_zero_vector_rejected(self):
        with self.assertRaises(ValueError): normalize([0.0,0.0])

if __name__=="__main__": unittest.main()
