import unittest
from tools.agenda_structure import outline_items


class AgendaStructureTests(unittest.TestCase):
    def test_nested_bookmarks_and_missing_parent_destination(self):
        toc = [[1, 'Table of Contents', 1],
               [2, 'Item 8.1 First report', 3],
               [3, 'Report', 3],
               [3, 'Attachments', -1],
               [4, 'Appendix A', 5],
               [2, 'Item 8.1.1 Second report', -1],
               [3, 'Report', 7]]
        items = outline_items(toc, 10)
        self.assertEqual([(i['start_page'], i['end_page']) for i in items], [(3, 6), (7, 10)])
        self.assertEqual(items[1]['start_evidence'], 'child_report_bookmark')
        self.assertEqual(items[0]['children'][1]['end_page'], 6)

    def test_unresolved_boundary_not_guessed(self):
        items = outline_items([[2, 'Item 8.1 A', 2], [2, 'Item 8.2 B', -1]], 10)
        self.assertTrue(all(i['status'] == 'needs_review' for i in items))

    def test_duplicate_start_requires_review(self):
        items = outline_items([[2, 'Item 8.1 A', 2], [2, 'Item 8.2 B', 2]], 10)
        self.assertIsNone(items[0]['end_page'])

    def test_no_outline(self):
        self.assertEqual(outline_items([], 10), [])


if __name__ == '__main__':
    unittest.main()
