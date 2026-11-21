"""Contract: pytest detection and failed-test extraction (section 6, pytest_parse.py)."""

from __future__ import annotations

import pytest

from testqueue.pytest_parse import collect_failed_tests, failed_test_from_line, is_pytest_command


@pytest.mark.parametrize(
    "command",
    [
        ["pytest"],
        ["pytest", "-x", "tests"],
        ["py.test", "tests"],
        ["python", "-m", "pytest", "-q"],
        [r"C:\proj\.venv\Scripts\python.exe", "-m", "pytest"],
        [r"C:\proj\.venv\Scripts\pytest.exe", "tests"],
        ["uv", "run", "pytest", "tests"],
        ["cd tests && pytest -x"],
    ],
)
def test_is_pytest(command: list[str]) -> None:
    assert is_pytest_command(command) is True


@pytest.mark.parametrize(
    "command",
    [
        ["python", "script.py"],
        ["npm", "test"],
        ["echo", "hello"],
        ["python", "-c", "print(1)"],
        [],
    ],
)
def test_is_not_pytest(command: list[str]) -> None:
    assert is_pytest_command(command) is False


@pytest.mark.parametrize(
    "line,expected",
    [
        ("FAILED tests/test_a.py::test_two - assert 1 == 2", "tests/test_a.py::test_two"),
        ("FAILED tests/test_a.py::test_two", "tests/test_a.py::test_two"),
        ("ERROR tests/test_a.py::test_setup - RuntimeError: boom", "tests/test_a.py::test_setup"),
        ("FAILED tests/test_a.py::TestX::test_m - ValueError", "tests/test_a.py::TestX::test_m"),
        (
            "FAILED tests/test_a.py::test_p[a b-1] - assert False",
            "tests/test_a.py::test_p[a b-1]",
        ),
        ("tests/test_a.py::test_two FAILED                    [ 50%]", "tests/test_a.py::test_two"),
        ("tests/test_a.py::test_setup ERROR                   [100%]", "tests/test_a.py::test_setup"),
        (
            "\x1b[31mFAILED\x1b[0m tests/test_a.py::\x1b[1mtest_two\x1b[0m - assert 1 == 2",
            "tests/test_a.py::test_two",
        ),
        ("FAILED tests/test_a.py::test_two - assert 1 == 2\r\n", "tests/test_a.py::test_two"),
    ],
)
def test_failed_lines(line: str, expected: str) -> None:
    assert failed_test_from_line(line) == expected


@pytest.mark.parametrize(
    "line",
    [
        "tests/test_a.py::test_one PASSED                    [ 50%]",
        "tests/test_a.py .F                                  [100%]",
        "=========== 1 failed, 1 passed in 0.03s ===========",
        "E       assert 1 == 2",
        "FAILED",
        "ERROR: file or directory not found: tests",
        "    FAILED tests/test_a.py::test_two  (indented quote from a log)",
        "",
    ],
)
def test_other_lines(line: str) -> None:
    assert failed_test_from_line(line) is None


def test_collect_is_ordered_and_deduplicated() -> None:
    lines = [
        "tests/test_a.py::test_one PASSED [ 33%]",
        "tests/test_a.py::test_two FAILED [ 66%]",
        "tests/test_b.py::test_three FAILED [100%]",
        "=========== short test summary info ===========",
        "FAILED tests/test_a.py::test_two - assert 1 == 2",
        "FAILED tests/test_b.py::test_three - KeyError: 'x'",
        "=========== 2 failed, 1 passed in 0.05s ===========",
    ]
    assert collect_failed_tests(lines) == [
        "tests/test_a.py::test_two",
        "tests/test_b.py::test_three",
    ]


def test_collect_nothing() -> None:
    assert collect_failed_tests(["all good", "2 passed in 0.01s"]) == []
