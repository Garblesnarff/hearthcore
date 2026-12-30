"""Hearthcore Oracle plugin: one read-only relay.py command, `oracle`. Short lines, safe to speak from."""
import importlib.util
from pathlib import Path
import sys

HELP = """relay.py oracle tools        List the read-only Oracle tools.
relay.py oracle TOOL [name=value ...]  Ask Oracle one read-only question and print its answer with source and age."""

HERE = Path(__file__).resolve().parent


def _load(name):
    """A sibling module by its exact path, so no folder on sys.path can shadow it."""
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, HERE / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


client = _load("oracle_client")


def parse_pairs(words):
    args = {}
    for word in words:
        key, sep, value = word.partition("=")
        if not sep:
            raise client.OracleError(f"Write arguments as name=value, not {client.clean(word, 40)!r}.")
        args[key] = int(value) if value.lstrip("-").isdigit() and len(value) < 10 else value
    return args


def oracle(argv):
    if not argv or argv[0] in ("-h", "--help"):
        sys.exit("Usage: relay.py oracle tools | relay.py oracle TOOL [name=value ...]")
    try:
        if argv == ["tools"]:
            print("Read-only Oracle tools: " + ", ".join(client.READ_TOOLS) + ".")
            return
        envelope = client.call(argv[0], parse_pairs(argv[1:]))
        print("\n".join(client.render(argv[0], envelope)))
    except client.OracleError as error:
        sys.exit(str(error))


COMMANDS = {"oracle": oracle}
