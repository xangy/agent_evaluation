"""The submission sanitizer (ADR-0008)."""

from __future__ import annotations

import pytest

from agent_evaluation.submission import MAX_SUBMISSION_BYTES, sanitize

MODIFY = """diff --git a/django/db/models/query.py b/django/db/models/query.py
index 1111111..2222222 100644
--- a/django/db/models/query.py
+++ b/django/db/models/query.py
@@ -10,3 +10,4 @@ class QuerySet:
     a
-    b
+    c
+    d
     e
"""


def files(result):
    return {f.path: (f.kept, f.reason) for f in result.files}


def test_compliant_modification_is_rewritten_without_untrusted_headings():
    result = sanitize(MODIFY.encode())
    assert result.classification == "compliant"
    assert "class QuerySet" not in result.evaluation_patch  # hunk section heading dropped
    assert "@@ -10,3 +10,4 @@\n     a\n-    b\n+    c\n+    d\n     e\n" in result.evaluation_patch
    assert sanitize(result.evaluation_patch.encode()).evaluation_patch == result.evaluation_patch


@pytest.mark.parametrize(
    "data, classification",
    [
        (None, "missing"),
        (b"x" * (MAX_SUBMISSION_BYTES + 1), "oversized"),
        (b"diff --git a/django/a.py b/django/a.py\n\x00", "malformed"),
        (b"\xff\xfe", "malformed"),
        (b"", "empty"),
        (b"  \n", "empty"),
        (b"Here is my fix:\n" + MODIFY.encode(), "malformed"),
        (MODIFY.replace("@@ -10,3 +10,4 @@", "@@ -10,3 +10,9 @@").encode(), "malformed"),
        (MODIFY.replace("     e\n", "?    e\n").encode(), "malformed"),
        (b'diff --git "a/django/\\303\\251.py" "b/django/\\303\\251.py"\n', "malformed"),
    ],
)
def test_classifications(data, classification):
    result = sanitize(data)
    assert result.classification == classification and result.evaluation_patch is None


@pytest.mark.parametrize(
    "path, reason",
    [
        ("tests/queries/tests.py", "outside django/**/*.py"),
        ("docs/ref/models.txt", "outside django/**/*.py"),
        ("django/conf/locale/fr/LC_MESSAGES/django.po", "outside django/**/*.py"),
        ("django/../setup.py", "unsafe path"),
        ("AUTHORS", "outside django/**/*.py"),
    ],
)
def test_out_of_scope_files_are_dropped(path, reason):
    other = MODIFY.replace("django/db/models/query.py", path)
    result = sanitize((MODIFY + other).encode())
    assert result.classification == "partially_compliant"
    assert files(result)[path] == (False, reason)
    assert path not in result.evaluation_patch
    assert sanitize(other.encode()).classification == "noncompliant"


def test_hidden_test_paths_are_dropped():
    result = sanitize(MODIFY.encode(), {"django/db/models/query.py"})
    assert result.classification == "noncompliant"
    assert files(result)["django/db/models/query.py"][1] == "touches a file changed by the hidden tests"


@pytest.mark.parametrize(
    "headers, reason",
    [
        ("old mode 100644\nnew mode 100755\n", "mode change"),
        ("similarity index 90%\nrename from django/a.py\nrename to django/b.py\n", "rename or copy"),
        ("new file mode 120000\n", "not a regular non-executable file"),
        ("index 1111111..2222222 100755\n", "not a regular non-executable file"),
    ],
)
def test_unsupported_operations_are_dropped(headers, reason):
    entry = f"diff --git a/django/a.py b/django/a.py\n{headers}"
    result = sanitize((MODIFY + entry).encode())
    assert files(result)["django/a.py"] == (False, reason)
    assert result.classification == "partially_compliant"


def test_binary_is_dropped():
    entry = "diff --git a/django/a.py b/django/a.py\nindex 1111111..2222222\nBinary files a/django/a.py and b/django/a.py differ\n"
    assert files(sanitize((MODIFY + entry).encode()))["django/a.py"] == (False, "binary")


def test_additions_deletions_and_duplicates():
    add = "diff --git a/django/new.py b/django/new.py\nnew file mode 100644\n--- /dev/null\n+++ b/django/new.py\n@@ -0,0 +1 @@\n+x = 1\n"
    delete = "diff --git a/django/old.py b/django/old.py\ndeleted file mode 100644\n--- a/django/old.py\n+++ /dev/null\n@@ -1 +0,0 @@\n-y = 2\n"
    result = sanitize((MODIFY + add + delete + MODIFY).encode())
    assert result.classification == "partially_compliant"
    ops = {(f.path, f.operation, f.kept) for f in result.files}
    assert ("django/new.py", "add", True) in ops and ("django/old.py", "delete", True) in ops
    assert [f.reason for f in result.files if not f.kept] == ["duplicate entry for this file"]
    assert "+++ /dev/null" in result.evaluation_patch and "--- /dev/null" in result.evaluation_patch


def test_no_newline_marker_is_kept():
    patch = MODIFY.replace("     e\n", "     e\n\\ No newline at end of file\n")
    result = sanitize(patch.encode())
    assert result.classification == "compliant" and "\\ No newline at end of file" in result.evaluation_patch


def test_golden_patches_pass_except_their_authors_edits():
    from pathlib import Path

    from agent_evaluation.dataset import load_dataset, patch_paths

    dataset = load_dataset(Path(__file__).resolve().parents[1] / "benchmarks" / "dataset.jsonl")
    partial = {}
    for row in dataset.instances:
        result = sanitize(row.patch.encode(), set(patch_paths(row.test_patch)))
        assert result.classification in ("compliant", "partially_compliant"), row.instance_id
        if result.classification == "partially_compliant":
            partial[row.instance_id] = [f.path for f in result.files if not f.kept]
    assert partial == {
        "django__django-21194": ["AUTHORS"],
        "django__django-21869": ["AUTHORS"],
        "django__django-22370": ["AUTHORS"],
    }
