"""Tests for the upstream triage report (triage_upstream.py).

All fixtures are synthetic sets.h snippets and database payloads.
The triage exists to start each VPMU parity job with the diagnosis
attached: it must catch shape changes (struct fields, new structs,
new quarantine entries, a failed test gate) and stay quiet for
purely additive rows of known shapes.
"""

from backend.services.spike import triage_upstream as triage


OLD_H = """\
// license:BSD-3-Clause
struct ProcGame
{
   const char* set;
   const char* title;
   uint32_t crc;
};
struct SpookyGame
{
   const char* set;
   const char* input_kind;
};
"""

NEW_H_FIELD_ADDED = """\
// license:BSD-3-Clause
struct ProcGame
{
   const char* set;
   const char* title;
   const char* full_version;
   uint32_t crc;
};
struct SpookyGame
{
   const char* set;
   const char* input_kind;
};
"""

NEW_H_STRUCT_ADDED = OLD_H + """
struct GodotEngine
{
   const char* version;
   int64_t size;
};
"""

NEW_H_COMMENT_ONLY = """\
// license:BSD-3-Clause
struct ProcGame
{
   const char* set;   // the set name
   const char* title; // a longer comment than before
   uint32_t crc;
};
struct SpookyGame
{
   const char* set;
   const char* input_kind;
};
"""


def _db(quarantine=(), **families):
    data = {name: [{}] * count for name, count in families.items()}
    return {"data": data,
            "quarantine": [{"set": name, "reason": reason}
                           for name, reason in quarantine]}


def test_parse_structs_keeps_order_and_signatures():
    structs = triage.parse_structs(OLD_H)
    assert structs["ProcGame"] == [
        "const char* set", "const char* title", "uint32_t crc"]
    assert structs["SpookyGame"] == ["const char* set",
                                     "const char* input_kind"]


def test_comment_only_change_is_not_a_shape_change():
    lines = triage.diff_structs(triage.parse_structs(OLD_H),
                                triage.parse_structs(NEW_H_COMMENT_ONLY))
    assert lines == []


def test_field_inserted_mid_struct_is_reported_in_place():
    lines = triage.diff_structs(triage.parse_structs(OLD_H),
                                triage.parse_structs(NEW_H_FIELD_ADDED))
    joined = "\n".join(lines)
    assert "ProcGame" in joined
    assert "added: `const char* full_version`" in joined
    assert "removed" not in joined


def test_new_struct_is_reported():
    lines = triage.diff_structs(triage.parse_structs(OLD_H),
                                triage.parse_structs(NEW_H_STRUCT_ADDED))
    assert any("New struct `GodotEngine`" in line for line in lines)


def test_new_quarantine_entry_needs_triage():
    old_db = _db(spooky_sets=4)
    new_db = _db(quarantine=(("beetlejuice_261119",
                              "unknown input kind 'beetlejuice'"),),
                 spooky_sets=5)
    markdown, needs, reasons = triage.build_report(
        old_db, new_db, OLD_H, OLD_H, "aaa", "bbb", tests_failed=False)
    assert needs is True
    assert any("beetlejuice_261119" in r for r in reasons)
    assert "unknown input kind 'beetlejuice'" in markdown


def test_struct_change_needs_triage_without_quarantine():
    _, needs, _ = triage.build_report(
        _db(), _db(), OLD_H, NEW_H_FIELD_ADDED, "aaa", "bbb",
        tests_failed=False)
    assert needs is True


def test_failed_test_gate_needs_triage_on_its_own():
    _, needs, reasons = triage.build_report(
        _db(), _db(), OLD_H, OLD_H, "aaa", "bbb", tests_failed=True)
    assert needs is True
    assert any("test gate" in r for r in reasons)


def test_purely_additive_rows_do_not_need_triage():
    old_db = _db(spike2_sets=77)
    new_db = _db(spike2_sets=80)
    markdown, needs, reasons = triage.build_report(
        old_db, new_db, OLD_H, OLD_H, "aaa", "bbb", tests_failed=False)
    assert needs is False
    assert reasons == []
    assert "spike2_sets: 77 -> 80" in markdown
