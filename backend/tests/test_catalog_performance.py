import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from app import document_indexer as catalog
from app import storage


class CatalogTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(catalog, "INDEX_PATH", Path(directory) / "index.json"))
        self.enterContext(patch.object(catalog, "LEGACY_INDEX_PATH", Path(directory) / "old.json"))
        self.chroma = self.enterContext(patch.object(catalog, "chroma_status", return_value={
            "vectors": 2,
            "documents": [{"documentId": "b", "course": "Physics", "title": "Circuits",
                           "chunks": 2, "embeddedChunks": 2}],
        }))
        self.chunks = [
            {"documentId": "a", "course": "CS", "title": "Pointers", "page": 4},
            {"documentId": "b", "course": "Physics", "title": "Circuits", "page": 1},
        ]
        catalog.save_index({"chunks": self.chunks})
        catalog._invalidate_catalog()
        self.addCleanup(catalog._invalidate_catalog)

    def test_concurrent_readers_share_one_scan_and_filter_independently(self):
        with patch.object(catalog, "load_index", wraps=catalog.load_index) as scan:
            with ThreadPoolExecutor(max_workers=8) as pool:
                results = list(pool.map(catalog.rag_status, ["CS", "Physics"] * 8))
            scan.assert_called_once()
        self.chroma.assert_called_once()
        self.assertEqual([item["documents"][0]["documentId"] for item in results], ["a", "b"] * 8)
        self.assertEqual(results[1]["documents"][0]["embeddedChunks"], 2)
        results[1]["vectorStore"]["documents"].clear()
        self.assertEqual(len(catalog.rag_status()["vectorStore"]["documents"]), 1)
        self.assertEqual(catalog.rag_status("absent")["documents"], [])

    def test_index_changes_and_deletions_refresh_cached_metadata(self):
        self.assertEqual(len(catalog.list_documents()), 2)
        catalog.save_index({"chunks": self.chunks + [dict(self.chunks[0], documentId="c")]})
        self.assertEqual(len(catalog.list_documents()), 3)
        with patch.object(catalog, "delete_chroma_document", return_value={}):
            catalog.delete_document("a", delete_file=False)
        self.assertEqual([doc["documentId"] for doc in catalog.list_documents("CS")], ["c"])


class StorageReadTests(unittest.TestCase):
    def test_repeated_reads_do_not_repeat_migrations_or_write_existing_user(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(
            storage, "DB_PATH", Path(directory) / "test.sqlite"
        ), patch.object(storage, "_initialize_schema", wraps=storage._initialize_schema) as migrate:
            storage.ensure_user("alice", name="Alice")
            with storage._connect() as witness:
                version = witness.execute("PRAGMA data_version").fetchone()[0]
                self.assertEqual(storage.ensure_user("alice")["name"], "Alice")
                storage.list_quiz_attempts(user_id="alice")
                storage.list_topic_mastery(user_id="alice")
                storage.list_calendar_events(user_id="alice")
                self.assertEqual(witness.execute("PRAGMA data_version").fetchone()[0], version)
            self.assertEqual(storage.ensure_user("alice", name="Alice B")["name"], "Alice B")
            migrate.assert_called_once()
