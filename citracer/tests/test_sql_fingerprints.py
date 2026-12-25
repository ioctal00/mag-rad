"""Grouping by SQL layout must preserve quoted values and identifiers."""
import pytest

from citracer.core.sql import has_top_level_order_by, normalize_sql, sql_hash
from citracer.reconstruction.plans import correlation_sql_hash


@pytest.mark.parametrize("literal", [
    "'a  b'", "'a''  b'", "'a  b -- /* keep */'", '"a  b"',
    "$$a  b -- /*keep*/$$", "$Tag$a  b $other$ /* */ $Tag$",
    r"E'it\'s  a  b -- /*keep*/'", "$član$a  b$član$",
])
def test_spaces_inside_quotes_are_part_of_the_fingerprint(literal):
    sql = f"SELECT {literal};"
    assert sql_hash(sql) != sql_hash(sql.replace("  ", " "))
    assert sql_hash(sql) == sql_hash(f"  select /* ignored */ {literal} -- end")


def test_only_layout_between_tokens_and_comments_is_normalized():
    text = "SELECT/*a /* nested */ b */x -- field\rFROM events;"
    assert normalize_sql(text) == "select x from events"
    assert sql_hash(text) == sql_hash("DECLARE c9 CURSOR FOR SELECT x FROM events;")
    assert correlation_sql_hash(text) != correlation_sql_hash("SELECT x FROM events;")
    assert correlation_sql_hash("SELECT 1;  ") == correlation_sql_hash("SELECT 1")


def test_order_by_detection_ignores_literals_and_nested_comments():
    assert not has_top_level_order_by(r"SELECT E'it\'s ORDER BY x'")
    assert not has_top_level_order_by("SELECT 1 /* outer /*inner*/ ORDER BY x */")
    assert has_top_level_order_by("SELECT col$tag$ FROM t ORDER/*x*/ BY col$tag$")
    assert has_top_level_order_by("SELECT 1 -- comment\rORDER BY 1")
