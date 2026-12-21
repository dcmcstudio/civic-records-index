from dataclasses import replace
import unittest
from tools.record_search import Page, search

P = Page("windsor", "meeting-a", "2026-12-07", "agenda", "agenda-a", "a"*64, 7,
         "https://example.invalid/agenda", "Synthetic agenda", "Walkerville heritage plan",
         "selected_public_source", "11.1")


class SearchTests(unittest.TestCase):
    def run_search(self, pages=(P,), query="walkerville", **kw):
        return search(pages, query, municipality="windsor", **kw)

    def test_provenance(self):
        result = self.run_search()
        self.assertEqual(result["status"], "unverified_research")
        hit = result["hits"][0]
        self.assertEqual((hit["sha256"], hit["page"], hit["source_url"], hit["item"]),
                         (P.sha256, 7, P.source_url, P.item))

    def test_phrase_and_terms(self):
        data = [P, replace(P, page=8, text="plan for heritage")]
        self.assertEqual(self.run_search(data, "heritage plan", phrase=True)["total"], 1)
        self.assertEqual(self.run_search(data, "heritage plan")["total"], 2)

    def test_scope(self):
        self.assertEqual(self.run_search([replace(P, municipality="other")])["total"], 0)

    def test_kind_and_meeting_filters(self):
        self.assertEqual(self.run_search(kind="minutes")["total"], 0)
        self.assertEqual(self.run_search(meeting_id="other")["total"], 0)

    def test_versions(self):
        data = [P, replace(P, sha256="b"*64)]
        self.assertEqual(self.run_search(data)["total"], 2)
        self.assertEqual(self.run_search(data, version="b"*64)["hits"][0]["sha256"], "b"*64)

    def test_newest_and_pagination(self):
        data = [P, replace(P, page=8, meeting_date="2026-12-08")]
        result = self.run_search(data, sort="newest", limit=1)
        self.assertEqual(result["total"], 2)
        self.assertEqual(result["hits"][0]["page"], 8)
        self.assertEqual(self.run_search(data, sort="newest", limit=1, offset=1)["hits"][0]["page"], 7)

    def test_duplicate(self):
        with self.assertRaises(ValueError):
            self.run_search([P, P])

    def test_refuse_unselected(self):
        with self.assertRaises(ValueError):
            self.run_search([replace(P, eligibility="private")])

    def test_invalid_provenance(self):
        for p in (replace(P, sha256="bad"), replace(P, page=0), replace(P, source_url="file:///x"),
                  replace(P, source_url="https://user:pass@example.invalid/"), replace(P, meeting_date="2026-02-30")):
            with self.subTest(p=p), self.assertRaises(ValueError):
                self.run_search([p])

    def test_query_operators_are_literal(self):
        self.assertEqual(self.run_search(query='"walkerville" OR plan')["total"], 0)
        self.assertEqual(self.run_search(query="walkerville*")["total"], 1)

    def test_injection_does_not_change_scope(self):
        self.assertEqual(self.run_search(meeting_id="' OR 1=1 --")["total"], 0)

    def test_limits_and_empty(self):
        for kwargs in ({"limit":0}, {"offset":-1}, {"query":"*"}, {"query":"x"*301}, {"sort":"bogus"}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                self.run_search(**kwargs)
        self.assertEqual(self.run_search([])["total"], 0)

    def test_plain_text_snippet(self):
        p = replace(P, text="<script>walkerville</script>")
        self.assertIn("<script>", self.run_search([p])["hits"][0]["excerpt"])

    def test_deterministic_tie_break(self):
        p2 = replace(P, page=8)
        self.assertEqual(self.run_search([P,p2])["hits"], self.run_search([p2,P])["hits"])


if __name__ == "__main__":
    unittest.main()
