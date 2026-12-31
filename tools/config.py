"""Check competition.yaml, and turn it into the settings the website and grader read.

    python3 tools/config.py          # check it
    python3 tools/config.py --json   # check it and print the settings
"""
import csv
import json
import pathlib
import re
import shlex
import sys

try:
    import yaml
except ImportError:
    sys.exit("PyYAML is missing. Run: pip install pyyaml")

ROOT = pathlib.Path(__file__).resolve().parent.parent
PATH = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*(/[A-Za-z0-9][A-Za-z0-9._-]*)*")
INTEGER = re.compile(r"[+-]?\d+")
NUMBER = re.compile(r"[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?")
START_SECONDS = 60  # room for a new machine to start and fetch its files


class Problem(Exception):
    pass


def check(ok, message):
    if not ok:
        raise Problem(message)


def section(raw, name, required, optional=()):
    value = raw.get(name)
    check(isinstance(value, dict), f"the '{name}' section is missing")
    extra = set(value) - set(required) - set(optional)
    check(not extra, f"{name} has an unknown setting: {', '.join(map(str, extra))}")
    missing = [k for k in required if k not in value]
    check(not missing, f"{name} is missing: {', '.join(missing)}")
    return value


def number(value, name, low, high, whole=False):
    kinds = int if whole else (int, float)
    check(isinstance(value, kinds) and not isinstance(value, bool) and low <= value <= high,
          f"{name} must be a {'whole ' if whole else ''}number from {low} to {high}")
    return value


def descriptions(value, name):
    """Accepts [a, b] or {a: text, b: text}. Returns {key: text}."""
    if isinstance(value, list):
        value = dict.fromkeys(value, "")
    check(isinstance(value, dict) and all(isinstance(k, str) for k in value),
          f"{name} must be a list of names, or names with descriptions")
    return {k: str(v or "") for k, v in value.items()}


def as_python(value):
    """How a value looks in Python code, with long text cut short for the website."""
    if isinstance(value, str):
        return json.dumps(value if len(value) <= 60 else value[:57] + "...", ensure_ascii=False)
    text = repr(value)
    return text if len(text) <= 60 else text[:57] + "..."


def example(item):
    parts = [f'{json.dumps(k, ensure_ascii=False)}: {as_python(v)}' for k, v in item.items()]
    return "{\n" + "".join(f"    {p},\n" for p in parts) + "}"


def from_csv(value):  # the same rule as runner-lambda/wrapper.py
    if value is None or not NUMBER.fullmatch(value):
        return value
    return int(value) if INTEGER.fullmatch(value) else float(value)


def first_input(path, name):
    """The first dictionary teams will get."""
    with open(path, encoding="utf-8-sig", newline="") as f:
        if path.suffix == ".csv":
            reader = csv.DictReader(f)
            keys, first = reader.fieldnames or [], next(reader, None)
            check(first, f"{name} has no rows")
            first = {k: from_csv(v) for k, v in first.items()}
        else:
            try:
                data = json.load(f)
            except ValueError as e:
                raise Problem(f"{name} is not valid JSON: {e}") from None
            check(isinstance(data, list) and data and all(isinstance(d, dict) for d in data),
                  f"{name} must be a list of dictionaries")
            first = data[0]
            keys = list(first)
    check(keys and all(keys), f"{name} has an empty column name, or no columns")
    return first


def example_file(root, source, name):
    check(isinstance(source, str) and PATH.fullmatch(source) and source.startswith("data/")
          and source.endswith((".csv", ".json")), f"{name} must be a .csv or .json file in data/")
    check((root / source).is_file(), f"{name}: can't find {source}")
    return first_input(root / source, source)


def load(root=ROOT):
    raw = yaml.safe_load((root / "competition.yaml").read_text(encoding="utf-8"))
    check(isinstance(raw, dict), "the file is empty")
    top = {"name", "title", "description", "upload", "submissions", "runner", "steps", "scoring"}
    check(not set(raw) - top, f"unknown section: {', '.join(map(str, set(raw) - top))}")
    check(isinstance(raw.get("name"), str) and re.fullmatch(r"[a-z0-9][a-z0-9-]{0,39}", raw["name"]),
          "name must be lowercase letters, digits and dashes")

    upload = section(raw, "upload", ["allow", "max_files", "max_mb"])
    check(isinstance(upload["allow"], list) and ".py" in upload["allow"] and all(
        isinstance(e, str) and re.fullmatch(r"\.[a-z0-9]+", e) for e in upload["allow"]),
        "upload.allow must be a list like [.py, .json], and include .py")
    number(upload["max_files"], "upload.max_files", 1, 100, whole=True)
    number(upload["max_mb"], "upload.max_mb", 0.01, 50)

    subs = section(raw, "submissions", ["every_minutes", "max_total"])
    number(subs["every_minutes"], "submissions.every_minutes", 0, 1440)
    number(subs["max_total"], "submissions.max_total", 1, 100000, whole=True)

    runner = section(raw, "runner", ["packages", "seconds", "memory_mb", "max_output_mb"], ["isolation"])
    check(isinstance(runner["packages"], list) and all(isinstance(p, str) for p in runner["packages"]),
          "runner.packages must be a list")
    check(isinstance(runner.get("isolation", True), bool), "runner.isolation must be true or false")
    number(runner["seconds"], "runner.seconds", 1, 780)
    number(runner["memory_mb"], "runner.memory_mb", 128, 9984, whole=True)
    number(runner["max_output_mb"], "runner.max_output_mb", 0.01, 200)

    check(isinstance(raw.get("steps"), list) and raw["steps"], "there are no steps")
    steps, made = [], {}
    for i, _ in enumerate(raw["steps"], 1):
        s = section({f"step {i}": raw["steps"][i - 1]}, f"step {i}",
                    ["file", "call", "in", "out", "returns"], ["describe", "example_in", "example_out"])
        check(isinstance(s["file"], str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*\.py", s["file"]),
              f"step {i}: file must be a .py file name")
        check(isinstance(s["call"], str) and s["call"].isidentifier(),
              f"step {i}: call must be a function name")
        check(isinstance(s["out"], str) and re.fullmatch(r"[A-Za-z0-9_-]+", s["out"]),
              f"step {i}: out must be a plain name, like predictions")
        check(s["out"] not in made, f"step {i}: an earlier step already uses out: {s['out']}")
        returns = descriptions(s["returns"], f"step {i}: returns")
        check(returns, f"step {i}: returns needs at least one key")
        source, told = s["in"], descriptions(s.get("describe") or {}, f"step {i}: describe")
        if source in made:
            keys, origin, sample = list(made[source]["returns"]), made[source]["call"], ""
        else:
            check(isinstance(source, str) and PATH.fullmatch(source) and source.startswith("data/")
                  and source.endswith((".csv", ".json")),
                  f"step {i}: in must be a .csv or .json file in data/, or the out of an earlier step")
            check((root / source).is_file(), f"step {i}: can't find {source}")
            first = first_input(root / source, source)
            keys, origin, sample = list(first), None, example(first)
        unknown = [k for k in told if k not in keys]
        check(not unknown, f"step {i}: describe mentions {', '.join(unknown)}, but {source} "
                           f"only has {', '.join(keys)}")
        if "example_in" in s:
            shown = example_file(root, s["example_in"], f"step {i}: example_in")
            check(set(shown) == set(keys), f"step {i}: {s['example_in']} has different columns from {source}")
            sample = example(shown)
        returned = ""
        if "example_out" in s:
            shown = example_file(root, s["example_out"], f"step {i}: example_out")
            if len(shown) == len(returns) == 1:  # an answers file can call its one column something else
                shown = dict(zip(returns, shown.values()))
            check(set(returns) <= set(shown), f"step {i}: {s['example_out']} doesn't have every key in returns")
            returned = example({k: shown[k] for k in returns})
        made[s["out"]] = {"returns": returns, "call": s["call"]}
        steps.append({"file": s["file"], "call": s["call"], "in": source, "out": s["out"],
                      "returns": returns, "gets": {k: told.get(k, "") for k in keys},
                      "example": sample, "returns_example": returned, "gets_from": origin,
                      "item": "row" if str(source).endswith(".csv") else "item"})
    longest = len(steps) * (runner["seconds"] + START_SECONDS) + 60
    check(longest <= 900, f"{len(steps)} steps of {runner['seconds']} seconds could take {longest} "
                          "seconds, and AWS stops the grader at 900")

    scoring = section(raw, "scoring", ["script", "best"], ["settings"])
    check(isinstance(scoring["script"], str) and (root / scoring["script"]).is_file(),
          f"can't find the scoring script: {scoring['script']}")
    check(scoring["best"] in ("lowest", "highest"), "scoring.best must be lowest or highest")

    return {"name": raw["name"], "title": str(raw.get("title") or raw["name"]),
            "description": str(raw.get("description") or "").strip(),
            "upload": upload, "submissions": subs, "runner": {"isolation": True, **runner},
            "steps": steps, "scoring": {"settings": {}, **scoring}}


if __name__ == "__main__":
    try:
        settings = load()
    except (Problem, yaml.YAMLError, OSError) as e:
        sys.exit(f"competition.yaml: {e}")
    if "--shell" in sys.argv:  # for the deploy scripts
        run, steps = settings["runner"], len(settings["steps"])
        for key, value in {
            "COMPETITION": settings["name"], "PACKAGES": " ".join(run["packages"]),
            "ISOLATION": "PER_TENANT" if run["isolation"] else "None",
            "RUNNER_MEMORY": run["memory_mb"] + 256,  # room for the runner itself
            "RUNNER_TIMEOUT": int(run["seconds"] + START_SECONDS),
            "GRADER_TIMEOUT": int(steps * (run["seconds"] + START_SECONDS) + 60),
        }.items():
            print(f"{key}={shlex.quote(str(value))}")
        sys.exit()
    print(json.dumps(settings) if "--json" in sys.argv
          else f"competition.yaml OK: {settings['name']}, {len(settings['steps'])} step(s)")
