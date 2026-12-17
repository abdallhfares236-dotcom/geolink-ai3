import ast
from pathlib import Path


ROOT = Path(__file__).resolve().parent


def _method_default(module_name: str, class_name: str, method_name: str, parameter: str):
    tree = ast.parse((ROOT / module_name).read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef) and node.name == class_name:
            for method in node.body:
                if isinstance(method, (ast.FunctionDef, ast.AsyncFunctionDef)) and method.name == method_name:
                    args = method.args.args
                    defaults = method.args.defaults
                    names = [arg.arg for arg in args]
                    if parameter not in names:
                        raise AssertionError(f"{parameter} not found in {class_name}.{method_name}")
                    index = names.index(parameter)
                    default_index = index - (len(args) - len(defaults))
                    if default_index < 0:
                        return None
                    return ast.literal_eval(defaults[default_index])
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
        "continuous_learning_commands.py", "ContinuousLearningCommands", "execute_command", "auto_commit"
    ) is False
