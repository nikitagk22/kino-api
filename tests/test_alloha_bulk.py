"""Guard tests for the Alloha/Apbugall full-catalog importer.

No network and no database: the module is loaded with stubbed ``aiohttp`` and
``asyncpg``, and the async tests use small fake pools/sessions.
"""

from __future__ import annotations

import csv
import importlib.util
import sys
import tempfile
import types
import unittest
from pathlib import Path
from typing import Any, Dict, List, Optional

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

for _name in ("aiohttp", "asyncpg"):
    sys.modules.setdefault(_name, types.ModuleType(_name))


def _load(name: str, relative: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / relative)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


bulk = _load("alloha_bulk_import_test", "scripts/alloha_bulk_import.py")


def _item(**overrides: Any) -> Dict[str, Any]:
    item: Dict[str, Any] = {
        "name": "Доктор Кто: Последнее рождество",
        "original_name": "Doctor Who: Last Christmas",
        "alternative_name": "Doctor Who: Last Christmas",
        "year": 2014,
        "ids": {"kp": 100, "imdb": "tt1234567", "tmdb": 999},
        "token": "ignored",
        "date": "2014-12-25",
        "category": {"slug": "movie", "name": "Фильмы"},
        "country": "Великобритания",
        "genre": "фантастика, драма",
        "rating": {"age": "16+", "mpaa": "PG-13", "kp": 8.1, "imdb": 8.0},
        "poster": "https://example.test/poster.jpg",
        "translations": [
            {"name": "Дублированный"},
            {"name": "Дублированный"},
            {"name": "LostFilm"},
        ],
    }
    item.update(overrides)
    return item


def _parsed(**overrides: Any) -> Dict[str, Any]:
    parsed = bulk.parse_item(_item(**overrides))
    assert parsed is not None
    return parsed


def _row(**overrides: Any) -> Dict[str, Any]:
    row: Dict[str, Any] = {
        "id": 999,
        "media_type": "movie",
        "title_ru": "Доктор Кто: Последнее рождество",
        "title_en": "Doctor Who: Last Christmas",
        "original_title": "Doctor Who: Last Christmas",
        "year": 2014,
        "kp_id": None,
        "imdb_id": "tt1234567",
        "kp_status": "pending",
        "mapping_status": None,
    }
    row.update(overrides)
    return row


class FakePool:
    def __init__(
        self,
        rows: Optional[List[Dict[str, Any]]] = None,
        *,
        update_status: str = "UPDATE 1",
        insert_row: Any = None,
    ) -> None:
        self.rows = rows or []
        self.update_status = update_status
        self.insert_row = (
            insert_row
            if insert_row is not None
            else {"kp_id": 100, "imdb_id": "tt1234567"}
        )
        self.fetch_calls: List[Any] = []
        self.execute_calls: List[Any] = []
        self.fetchrow_calls: List[Any] = []

    async def fetch(self, query: str, *args: Any) -> List[Dict[str, Any]]:
        self.fetch_calls.append((query, args))
        return list(self.rows)

    async def execute(self, query: str, *args: Any) -> str:
        self.execute_calls.append((query, args))
        return self.update_status

    async def fetchrow(self, query: str, *args: Any) -> Any:
        self.fetchrow_calls.append((query, args))
        return self.insert_row


class FakeResponse:
    def __init__(self, payload: Any, status: int = 200) -> None:
        self.payload = payload
        self.status = status

    async def json(self, content_type: Any = None) -> Any:
        return self.payload


class FakeRequest:
    def __init__(self, response: FakeResponse) -> None:
        self.response = response

    async def __aenter__(self) -> FakeResponse:
        return self.response

    async def __aexit__(self, *args: Any) -> bool:
        return False


class FakeSession:
    def __init__(self, pages: Dict[int, Dict[str, Any]]) -> None:
        self.pages = pages
        self.requests: List[Any] = []

    def get(self, url: str, **kwargs: Any) -> FakeRequest:
        page = int((kwargs.get("params") or {}).get("page") or 1)
        self.requests.append((url, kwargs))
        return FakeRequest(FakeResponse(self.pages[page]))

    async def close(self) -> None:
        pass


def _page(page: int, has_more: Any = None, next_url: Any = None) -> Dict[str, Any]:
    meta: Dict[str, Any] = {"current_page": page, "per_page": 30}
    if has_more is not None:
        meta["has_more"] = has_more
    return {
        "data": [_item()],
        "links": {"next": next_url},
        "meta": meta,
    }


class ParserTests(unittest.TestCase):
    def test_category_mapping(self) -> None:
        self.assertEqual(bulk.category_media_type("movie"), "movie")
        self.assertEqual(bulk.category_media_type("anime"), "movie")
        self.assertEqual(bulk.category_media_type("documentary"), "movie")
        self.assertEqual(bulk.category_media_type("serial"), "tv")
        self.assertEqual(bulk.category_media_type("anime-serial"), "tv")
        self.assertEqual(bulk.category_media_type("tv-show"), "tv")
        self.assertIsNone(bulk.category_media_type("trailer"))
        self.assertIsNone(bulk.category_media_type(None))

    def test_parse_item_normalizes_ids_and_titles(self) -> None:
        parsed = _parsed()
        self.assertEqual(parsed["media_type"], "movie")
        self.assertEqual(parsed["kp_id"], 100)
        self.assertEqual(parsed["tmdb_id"], 999)
        self.assertEqual(parsed["imdb_id"], "tt1234567")
        self.assertEqual(parsed["title_ru"], "Доктор Кто: Последнее рождество")
        self.assertEqual(parsed["title_en"], "Doctor Who: Last Christmas")
        self.assertEqual(parsed["original_title"], "Doctor Who: Last Christmas")
        self.assertEqual(parsed["year"], 2014)
        self.assertEqual(parsed["poster"], "https://example.test/poster.jpg")
        self.assertFalse(parsed["poster_invalid"])
        self.assertEqual(parsed["voiceovers"], ["Дублированный", "LostFilm"])

    def test_parse_item_accepts_string_year_and_rejects_bad_ids(self) -> None:
        parsed = _parsed(year="2014", ids={"kp": "100", "tmdb": "999", "imdb": "bad"})
        self.assertEqual(parsed["year"], 2014)
        self.assertEqual(parsed["kp_id"], 100)
        self.assertEqual(parsed["tmdb_id"], 999)
        self.assertIsNone(parsed["imdb_id"])

    def test_parse_item_requires_title_and_known_category(self) -> None:
        self.assertIsNone(bulk.parse_item(_item(name=None, original_name=None, alternative_name=None)))
        self.assertIsNone(bulk.parse_item(_item(category={"slug": "unknown", "name": "X"})))
        self.assertIsNone(bulk.parse_item(None))

    def test_latin_title_is_not_stored_in_title_ru(self) -> None:
        parsed = _parsed(
            name="Doctor Who: Last Christmas",
            original_name="Doctor Who: Last Christmas",
            alternative_name=None,
        )
        self.assertIsNone(parsed["title_ru"])
        self.assertEqual(parsed["title_en"], "Doctor Who: Last Christmas")

    def test_cyrillic_alternative_is_used_for_title_ru(self) -> None:
        parsed = _parsed(
            name="Doctor Who: Last Christmas",
            original_name="Doctor Who: Last Christmas",
            alternative_name="Доктор Кто: Последнее рождество",
        )
        self.assertEqual(parsed["title_ru"], "Доктор Кто: Последнее рождество")
        self.assertEqual(parsed["title_en"], "Doctor Who: Last Christmas")


class TitleYearValidationTests(unittest.TestCase):
    def test_matching_title_and_year(self) -> None:
        valid, reason = bulk.validate_title_year(_row(), _parsed())
        self.assertTrue(valid, reason)
        self.assertEqual(reason, "")

    def test_title_similarity_is_used(self) -> None:
        row = _row(title_ru="Доктор Кто: Последнее рождество!", title_en=None, original_title=None)
        item = _parsed(original_name=None, alternative_name=None)
        valid, reason = bulk.validate_title_year(row, item)
        self.assertTrue(valid, reason)
        self.assertGreaterEqual(bulk.best_title_similarity(row, item), 0.86)

    def test_year_outside_tolerance_is_rejected(self) -> None:
        valid, reason = bulk.validate_title_year(_row(year=2016), _parsed())
        self.assertFalse(valid)
        self.assertTrue(reason.startswith("year_mismatch"))

    def test_year_inside_tolerance_is_accepted(self) -> None:
        valid, _ = bulk.validate_title_year(_row(year=2015), _parsed())
        self.assertTrue(valid)

    def test_unrelated_title_same_year_is_rejected(self) -> None:
        row = _row(
            title_ru="Совсем другой фильм",
            title_en="A Completely Different Film",
            original_title="A Completely Different Film",
        )
        valid, reason = bulk.validate_title_year(row, _parsed())
        self.assertFalse(valid)
        self.assertTrue(reason.startswith("title_mismatch"))

    def test_media_type_mismatch_is_rejected(self) -> None:
        valid, reason = bulk.validate_title_year(_row(media_type="tv"), _parsed())
        self.assertFalse(valid)
        self.assertTrue(reason.startswith("type_mismatch"))

    def test_missing_row_year_does_not_reject_a_title_match(self) -> None:
        valid, _ = bulk.validate_title_year(_row(year=None), _parsed())
        self.assertTrue(valid)


class ExistingRowTests(unittest.IsolatedAsyncioTestCase):
    async def test_fills_missing_kp_and_marks_mapping_verified(self) -> None:
        pool = FakePool([_row()])
        report = await bulk.process_item(pool, _parsed())
        self.assertEqual(report["action"], "filled_kp")
        self.assertEqual(pool.fetchrow_calls, [])
        self.assertEqual(len(pool.execute_calls), 1)
        sql, args = pool.execute_calls[0]
        compact = " ".join(sql.split())
        self.assertIn("kp_status = 'done'", compact)
        self.assertIn("mapping_status = 'verified'", compact)
        self.assertIn("mapping_conflict = NULL", compact)
        self.assertIn("mapping_checked_at = NOW()", compact)
        self.assertIn("kp_year = $2::smallint", compact)
        self.assertIn("updated_at = NOW()", compact)
        self.assertIn("voiceovers = $6::jsonb", compact)
        self.assertIn("alloha_voiceovers_checked_at = NOW()", compact)
        self.assertIn("target.kp_id IS NULL", compact)
        self.assertIn("owner.kp_id = $1", compact)
        self.assertNotIn("rating_kp", compact)
        self.assertEqual(args[0], 100)
        self.assertEqual(args[1], 2014)
        self.assertIn('"poster": "https://example.test/poster.jpg"', args[2])
        self.assertEqual(args[3], 999)
        self.assertEqual(args[4], "movie")
        self.assertEqual(args[5], '["Дублированный", "LostFilm"]')

    async def test_fill_does_not_touch_existing_kp_but_refreshes_voiceovers(self) -> None:
        pool = FakePool([_row(kp_id=100)])
        report = await bulk.process_item(pool, _parsed())
        self.assertEqual(report["action"], "skipped")
        self.assertEqual(report["reason"], "already_mapped")
        self.assertEqual(len(pool.execute_calls), 1)
        sql, args = pool.execute_calls[0]
        self.assertIn("UPDATE titles", sql)
        self.assertIn("voiceovers = $3::jsonb", sql)
        self.assertEqual(args[2], '["Дублированный", "LostFilm"]')

    async def test_fill_skips_different_existing_kp(self) -> None:
        pool = FakePool([_row(kp_id=555)])
        report = await bulk.process_item(pool, _parsed())
        self.assertEqual(report["action"], "duplicate_kp")
        self.assertEqual(pool.execute_calls, [])

    async def test_imdb_mismatch_is_skipped_without_writing(self) -> None:
        pool = FakePool([_row(imdb_id="tt9999999")])
        report = await bulk.process_item(pool, _parsed())
        self.assertEqual(report["action"], "imdb_mismatch")
        self.assertTrue(report["reason"].startswith("imdb:"))
        self.assertEqual(pool.execute_calls, [])
        self.assertEqual(pool.fetchrow_calls, [])

    async def test_tmdb_mismatch_is_skipped_without_writing(self) -> None:
        pool = FakePool([_row(id=555)])
        report = await bulk.process_item(pool, _parsed())
        self.assertEqual(report["action"], "tmdb_mismatch")
        self.assertTrue(report["reason"].startswith("tmdb:"))
        self.assertEqual(pool.execute_calls, [])

    async def test_title_mismatch_is_skipped_without_writing(self) -> None:
        pool = FakePool([_row(
            title_ru="Совсем другой фильм",
            title_en="A Completely Different Film",
            original_title="A Completely Different Film",
        )])
        report = await bulk.process_item(pool, _parsed())
        self.assertEqual(report["action"], "skipped")
        self.assertIn("title_mismatch", report["reason"])
        self.assertEqual(pool.execute_calls, [])

    async def test_update_zero_is_reported(self) -> None:
        pool = FakePool([_row()], update_status="UPDATE 0")
        report = await bulk.process_item(pool, _parsed())
        self.assertEqual(report["action"], "skipped")
        self.assertEqual(report["reason"], "not_updated")

    async def test_fill_targets_matched_negative_row_key(self) -> None:
        # The incoming item has a TMDB id, but the row is the provider's
        # technical (negative) card found by IMDb.  The UPDATE must use -100.
        pool = FakePool([_row(id=-100)])
        report = await bulk.process_item(pool, _parsed())
        self.assertEqual(report["action"], "filled_kp")
        _, args = pool.execute_calls[0]
        self.assertEqual(args[3], -100)
        self.assertEqual(args[4], "movie")


class InsertTests(unittest.IsolatedAsyncioTestCase):
    async def test_insert_uses_tmdb_id_and_expected_params(self) -> None:
        pool = FakePool([], insert_row={"kp_id": 100, "imdb_id": "tt1234567"})
        report = await bulk.process_item(pool, _parsed())
        self.assertEqual(report["action"], "inserted_kp_only")
        self.assertEqual(len(pool.fetchrow_calls), 1)
        sql, args = pool.fetchrow_calls[0]
        compact = " ".join(sql.split())
        self.assertIn("INSERT INTO titles", compact)
        self.assertIn("RETURNING kp_id, imdb_id", compact)
        self.assertNotIn("rating_kp", compact)
        self.assertNotIn("rating_imdb", compact)
        self.assertIn("'done', 'done', 'done', 'verified'", compact)
        self.assertIn("'verified', NULL, NOW(), NOW()", compact)
        # year and kp_year are different column types (integer/smallint);
        # they must be separate parameters or asyncpg reports ambiguity.
        self.assertIn("$13::smallint", compact)
        self.assertEqual(args[0], 999)          # TMDB id
        self.assertEqual(args[1], "movie")
        self.assertEqual(args[2], "Доктор Кто: Последнее рождество")
        self.assertEqual(args[3], "Doctor Who: Last Christmas")
        self.assertEqual(args[4], "Doctor Who: Last Christmas")
        self.assertEqual(args[5], 2014)
        self.assertEqual(args[6], "фантастика, драма")
        self.assertEqual(args[7], "Великобритания")
        self.assertEqual(args[8], 100)
        self.assertEqual(args[9], "tt1234567")
        self.assertIn('"poster": "https://example.test/poster.jpg"', args[10])
        self.assertEqual(args[11], "https://example.test/poster.jpg")
        self.assertEqual(args[12], 2014)

    async def test_insert_without_tmdb_uses_negative_kp_id(self) -> None:
        parsed = _parsed(ids={"kp": 100, "imdb": "tt1234567"})
        pool = FakePool([], insert_row={"kp_id": 100, "imdb_id": "tt1234567"})
        await bulk.process_item(pool, parsed)
        sql, args = pool.fetchrow_calls[0]
        self.assertEqual(args[0], -100)
        self.assertEqual(bulk.insert_id(parsed), -100)
        self.assertIn("RETURNING kp_id, imdb_id", sql)

    async def test_unique_violation_is_reported_as_duplicate_kp(self) -> None:
        class UniqueViolationError(Exception):
            pass

        pool = FakePool([])

        async def failing_fetchrow(query: str, *args: Any) -> Any:
            raise UniqueViolationError("duplicate key value violates unique constraint")

        pool.fetchrow = failing_fetchrow  # type: ignore[assignment]
        report = await bulk.process_item(pool, _parsed())
        self.assertEqual(report["action"], "duplicate_kp")
        self.assertEqual(report["reason"], "duplicate_kp")

    async def test_duplicate_trigger_clears_kp_and_row_is_reported(self) -> None:
        pool = FakePool([], insert_row={"kp_id": None, "imdb_id": "tt1234567"})
        report = await bulk.process_item(pool, _parsed())
        self.assertEqual(report["action"], "duplicate_kp")
        self.assertEqual(report["reason"], "duplicate_kp_trigger")
        self.assertTrue(any("DELETE FROM titles" in query for query, _ in pool.execute_calls))

    async def test_insert_without_kp_is_skipped(self) -> None:
        parsed = _parsed(ids={"tmdb": 999, "imdb": "tt1234567"})
        pool = FakePool([])
        report = await bulk.process_item(pool, parsed)
        self.assertEqual(report["action"], "skipped")
        self.assertEqual(report["reason"], "no_kp")
        self.assertEqual(pool.fetchrow_calls, [])

    async def test_only_missing_kp_never_inserts(self) -> None:
        pool = FakePool([])
        report = await bulk.process_item(pool, _parsed(), only_missing_kp=True)
        self.assertEqual(report["action"], "skipped")
        self.assertEqual(report["reason"], "no_existing_row")
        self.assertEqual(pool.fetchrow_calls, [])


class PosterTests(unittest.IsolatedAsyncioTestCase):
    def test_placeholder_poster_is_invalid(self) -> None:
        parsed = _parsed(poster="https://example.test/no-poster.png")
        self.assertIsNone(parsed["poster"])
        self.assertTrue(parsed["poster_invalid"])
        self.assertEqual(parsed["poster_status"], "invalid")

    def test_relative_and_empty_posters_are_not_stored(self) -> None:
        self.assertIsNone(_parsed(poster="/poster.jpg")["poster"])
        self.assertEqual(_parsed(poster="")["poster_status"], "missing")

    async def test_invalid_poster_does_not_block_fill(self) -> None:
        parsed = _parsed(poster="not-a-url")
        pool = FakePool([_row()])
        report = await bulk.process_item(pool, parsed)
        self.assertEqual(report["action"], "filled_kp")
        self.assertEqual(report["poster_action"], "invalid_poster")
        self.assertEqual(report["poster_status"], "invalid")
        _, args = pool.execute_calls[0]
        self.assertEqual(args[2], "{}")

    async def test_invalid_poster_does_not_block_insert(self) -> None:
        parsed = _parsed(poster="https://example.test/no-poster.png")
        pool = FakePool([], insert_row={"kp_id": 100, "imdb_id": "tt1234567"})
        report = await bulk.process_item(pool, parsed)
        self.assertEqual(report["action"], "inserted_kp_only")
        _, args = pool.fetchrow_calls[0]
        self.assertEqual(args[10], "{}")
        self.assertIsNone(args[11])
        self.assertEqual(args[13], '["Дублированный", "LostFilm"]')


class DryRunTests(unittest.IsolatedAsyncioTestCase):
    async def test_dry_run_fill_does_not_write(self) -> None:
        pool = FakePool([_row()])
        report = await bulk.process_item(pool, _parsed(), dry_run=True)
        self.assertEqual(report["action"], "would_fill_kp")
        self.assertEqual(pool.execute_calls, [])
        self.assertEqual(pool.fetchrow_calls, [])

    async def test_dry_run_insert_does_not_write(self) -> None:
        pool = FakePool([])
        report = await bulk.process_item(pool, _parsed(), dry_run=True)
        self.assertEqual(report["action"], "would_insert_kp_only")
        self.assertEqual(pool.fetchrow_calls, [])
        self.assertEqual(pool.execute_calls, [])


class PaginationTests(unittest.IsolatedAsyncioTestCase):
    async def test_meta_has_more_and_links_next_terminate(self) -> None:
        pages = {
            1: _page(1, has_more=True, next_url="https://example.test?page=2"),
            2: _page(2, next_url="https://example.test?page=3"),
            3: _page(3, has_more=False, next_url=None),
        }
        session = FakeSession(pages)

        async def fetch(page: int):
            return await bulk.fetch_page(session, page, headers={"X-Test": "1"})

        seen = []
        async for page_number, payload in bulk.iter_pages(fetch):
            seen.append((page_number, len(payload["data"])))
        self.assertEqual(seen, [(1, 1), (2, 1), (3, 1)])
        self.assertEqual([request[1]["params"]["page"] for request in session.requests], [1, 2, 3])

    async def test_links_next_alone_keeps_paging(self) -> None:
        pages = {
            1: _page(1, next_url="https://example.test?page=2"),
            2: _page(2, has_more=False, next_url=None),
        }
        session = FakeSession(pages)

        async def fetch(page: int):
            return await bulk.fetch_page(session, page)

        seen = [page async for page, _ in bulk.iter_pages(fetch)]
        self.assertEqual(seen, [1, 2])

    async def test_meta_false_overrides_stale_next_link(self) -> None:
        self.assertFalse(bulk.page_has_more(_page(1, has_more=False, next_url="https://x?page=2")))
        self.assertTrue(bulk.page_has_more(_page(1, has_more=True)))
        self.assertFalse(bulk.page_has_more({"data": [], "meta": {}, "links": {}}))

    async def test_max_pages_stops_without_extra_request(self) -> None:
        pages = {
            1: _page(1, has_more=True),
            2: _page(2, has_more=True),
            3: _page(3, has_more=False),
        }
        session = FakeSession(pages)

        async def fetch(page: int):
            return await bulk.fetch_page(session, page)

        seen = [page async for page, _ in bulk.iter_pages(fetch, max_pages=2)]
        self.assertEqual(seen, [1, 2])
        self.assertEqual(len(session.requests), 2)

    async def test_bad_payload_stops_pagination(self) -> None:
        async def fetch(page: int):
            return {"data": "not-a-list"}

        seen = [page async for page, _ in bulk.iter_pages(fetch)]
        self.assertEqual(seen, [])


class RunTests(unittest.IsolatedAsyncioTestCase):
    async def test_run_dry_run_uses_fake_pool_and_session_report(self) -> None:
        pages = {1: _page(1, has_more=False, next_url=None)}
        session = FakeSession(pages)
        pool = FakePool([])
        args = types.SimpleNamespace(
            token="test-token",
            rps=0,
            base_url="https://example.test/v2/movies",
            start_page=1,
            pages=0,
            limit=0,
            only_missing_kp=False,
            dry_run=True,
            report="",
        )
        with tempfile.TemporaryDirectory() as directory:
            args.report = str(Path(directory) / "report.csv")
            code = await bulk.run(args, pool=pool, session=session)
            self.assertEqual(code, 0)
            self.assertEqual(pool.fetchrow_calls, [])
            self.assertEqual(pool.execute_calls, [])
            with open(args.report, newline="", encoding="utf-8") as handle:
                rows = list(csv.DictReader(handle))
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["action"], "would_insert_kp_only")
            self.assertEqual(rows[0]["tmdb_id"], "999")
            self.assertEqual(rows[0]["kp_id"], "100")
            self.assertEqual(len(session.requests), 1)

    async def test_run_respects_limit_and_start_page(self) -> None:
        pages = {
            2: _page(2, has_more=True),
            3: _page(3, has_more=False),
        }
        session = FakeSession(pages)
        pool = FakePool([])
        args = types.SimpleNamespace(
            token="test-token",
            rps=0,
            base_url="https://example.test/v2/movies",
            start_page=2,
            pages=0,
            limit=1,
            only_missing_kp=False,
            dry_run=True,
            report="",
        )
        code = await bulk.run(args, pool=pool, session=session)
        self.assertEqual(code, 0)
        self.assertEqual(len(session.requests), 1)
        self.assertEqual(session.requests[0][1]["params"]["page"], 2)
        self.assertEqual(len(pool.fetch_calls), 1)


if __name__ == "__main__":
    unittest.main()
