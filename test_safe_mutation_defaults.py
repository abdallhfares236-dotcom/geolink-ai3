import ast
from pathlib import Path


ROOT = Path(__file__).resolve().parent


def _method_default(module_name: str, class_name: str, method_name: str, parameter: str):
    tree = ast.parse((ROOT / module_name).read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef) and node.name == class_name:
            for method in node.body:
                if isinstance(method, (ast.FunctionDef, ast.AsyncFunctionDef)) and method.name == method_name:
                    positional_names = [arg.arg for arg in method.args.args]
                    positional_defaults = method.args.defaults
                    if parameter in positional_names:
                        index = positional_names.index(parameter)
                        default_index = index - (len(positional_names) - len(positional_defaults))
                        if default_index < 0:
                            return None
                        return ast.literal_eval(positional_defaults[default_index])

                    keyword_only_names = [arg.arg for arg in method.args.kwonlyargs]
                    if parameter in keyword_only_names:
                        index = keyword_only_names.index(parameter)
                        default = method.args.kw_defaults[index]
                        return None if default is None else ast.literal_eval(default)
                    raise AssertionError(f"{parameter} not found in {class_name}.{method_name}")
    raise AssertionError(f"{class_name}.{method_name} not found")


def test_orchestrator_mutations_are_opt_in_by_default():
    assert _method_default(
        "geolink_orchestrator.py", "GeoLinkOrchestrator", "execute_full_cycle", "auto_commit"
    ) is False
    assert _method_default(
        "geolink_orchestrator.py", "GeoLinkOrchestrator", "run_iterative_self_training", "auto_commit"
    ) is False


def test_learning_command_mutations_are_opt_in_by_default():
    assert _method_default(
        "continuous_learning_commands.py", "ContinuousWebToolLearner", "execute_command", "auto_commit"
    ) is False
