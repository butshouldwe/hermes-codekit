import codekit


def test_version_is_a_string() -> None:
    assert isinstance(codekit.__version__, str)
