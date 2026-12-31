# Runs next to the team's code, in its own process with no AWS keys or links.
# Loads their file, calls their function once per dictionary, and writes each
# returned dictionary to disk as one line of JSON.
#
# The team's code could tamper with anything in this process, so the checks here
# only give honest teams clear errors. The grader checks the results again.

import base64
import csv
import errno
import importlib.util
import json
import os
import re
import sys
import traceback

INTEGER = re.compile(r"[+-]?\d+")
NUMBER = re.compile(r"[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?")


class TeamError(Exception):
    pass


def from_csv(value):
    if value is None:
        return None
    if INTEGER.fullmatch(value):
        return int(value)
    return float(value) if NUMBER.fullmatch(value) else value


def to_bytes(d):
    # JSON can't hold bytes, so they travel as {"$bytes": "..."}
    return base64.b64decode(d["$bytes"]) if set(d) == {"$bytes"} else d


def to_json(value):
    if isinstance(value, (bytes, bytearray)):
        return {"$bytes": base64.b64encode(value).decode()}
    if hasattr(value, "tolist"):  # numpy numbers and arrays
        return value.tolist()
    raise TeamError(f"can't save a value of type {type(value).__name__}")


def dictionaries(path):
    with open(path, encoding="utf-8-sig", newline="") as f:
        if path.endswith(".csv"):
            for row in csv.DictReader(f):
                yield {k: from_csv(v) for k, v in row.items()}
        elif path.endswith(".jsonl"):
            for line in f:
                yield json.loads(line, object_hook=to_bytes)
        else:
            yield from json.load(f, object_hook=to_bytes)


def load_function(file, name):
    sys.path[0] = os.getcwd()  # their other .py files can be imported
    module_name = os.path.splitext(file)[0]
    spec = importlib.util.spec_from_file_location(module_name, os.path.abspath(file))
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    function = getattr(module, name, None)
    if not callable(function):
        raise TeamError(f"{file} must define a function called {name}")
    return function


def main(job):
    function = load_function(job["file"], job["call"])
    with open(job["results"], "w", encoding="utf-8") as out:
        for number, item in enumerate(dictionaries(job["input"]), 1):
            result = function(item)
            if not isinstance(result, dict):
                raise TeamError(f"{job['call']} must return a dictionary, "
                                f"got {type(result).__name__} (input {number})")
            for key in job["returns"]:
                if key not in result:
                    raise TeamError(f"{job['call']} didn't return '{key}' (input {number})")
            try:
                line = json.dumps(result, default=to_json, allow_nan=False)
            except (ValueError, TypeError) as e:
                raise TeamError(f"can't save the result for input {number}: {e}") from None
            out.write(line + "\n")


def explain(e, file):
    if isinstance(e, TeamError):
        return str(e)
    if isinstance(e, OSError) and e.errno == errno.EFBIG:
        return "wrote more than the output limit"
    where = file
    for frame in traceback.extract_tb(e.__traceback__):
        if os.path.dirname(frame.filename) == os.getcwd():
            where = f"{os.path.basename(frame.filename)} line {frame.lineno}"
    return f"{where}: {type(e).__name__}: {e}"


if __name__ == "__main__":
    job = json.loads(sys.argv[1])
    try:
        main(job)
    except BaseException as e:  # includes sys.exit() in the team's code
        traceback.print_exc()
        with open(job["error"], "w", encoding="utf-8") as f:
            f.write(explain(e, job["file"])[:900])
        sys.stdout.flush()
        os._exit(1)
