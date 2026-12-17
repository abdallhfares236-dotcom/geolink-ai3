import pytest

from background_runner import load_factory


@pytest.mark.parametrize("spec", ["", "module", ":factory", "module:", "bad-name:factory", "module:bad-name", "a..b:factory"])
def test_factory_specification_must_be_a_trusted_python_import_path(spec):
    with pytest.raises(ValueError):
        load_factory(spec)


def test_factory_must_resolve_to_a_callable():
    with pytest.raises(TypeError, match="not callable"):
        load_factory("json:loads_not_a_real_function")


def test_factory_loader_resolves_standard_library_callable():
    factory = load_factory("json:loads")
    assert callable(factory)
