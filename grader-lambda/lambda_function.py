# The grader. Follows the steps in the competition's YAML, scores the result and
# keeps the history. The same for every competition: score.py is the part that changes.
#
# It holds the answers and the database access, so it never runs or loads anything a
# team uploaded. Results files are treated as untrusted plain data.

import base64
import csv
import json
import math
import os
import re
import tempfile
import time
from decimal import Decimal

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

HERE = os.path.dirname(os.path.abspath(__file__))
REGION = os.environ.get("AWS_REGION", "us-east-1")
LINK_SECONDS = 900
NUMBER = re.compile(r"[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?")


class Rejected(Exception):
    """The submission is at fault. The team sees the message."""


class Busy(Exception):
    """Our side is at fault. The attempt doesn't count."""


# --- reading data files ----------------------------------------------------

def _bytes(d):
    return base64.b64decode(d["$bytes"]) if set(d) == {"$bytes"} else d


def _no_constants(name):
    raise ValueError(f"{name} is not allowed")


def _all_finite(value):
    if isinstance(value, float):
        return math.isfinite(value)
    if isinstance(value, dict):
        return all(map(_all_finite, value.values()))
    return all(map(_all_finite, value)) if isinstance(value, list) else True


def read_dictionaries(path):
    with open(path, encoding="utf-8-sig", newline="") as f:
        if path.endswith(".csv"):
            for row in csv.DictReader(f):
                yield {k: float(v) if v and NUMBER.fullmatch(v) else v for k, v in row.items()}
        elif path.endswith(".jsonl"):
            for line in f:
                yield json.loads(line, object_hook=_bytes, parse_constant=_no_constants)
        else:
            yield from json.load(f, object_hook=_bytes)


def check_results(path, step, expected):
    """The runner checked this too, but beside the team's code, so it can't be trusted."""
    count = 0
    try:
        for count, item in enumerate(read_dictionaries(path), 1):
            if not isinstance(item, dict):
                raise Rejected(f"result {count} is not a dictionary")
            for key in step["returns"]:
                if key not in item:
                    raise Rejected(f"result {count} is missing '{key}'")
            if not _all_finite(item):
                raise Rejected(f"result {count} has an infinite number")
            if count > expected:
                break
    except (ValueError, RecursionError, TypeError):
        raise Rejected(f"result {count + 1} is not valid") from None
    if count != expected:
        raise Rejected(f"expected {expected} results, got {'more' if count > expected else count}")


# --- what score.py gets ----------------------------------------------------

class Submission:
    def __init__(self, files, runs, upload_bytes, settings):
        self._files = files
        self.runs = runs                      # [{"call", "seconds", "memory_mb"}, ...]
        self.seconds = sum(r["seconds"] for r in runs)
        self.memory_mb = max(r["memory_mb"] for r in runs)
        self.upload_mb = upload_bytes / 1_000_000
        self.settings = settings

    def rows(self, name):
        """The dictionaries in any step's `in` or `out`, one at a time."""
        return read_dictionaries(self._files[name])

    def answers(self, name):
        """The dictionaries in a file from private/."""
        return read_dictionaries(os.path.join(HERE, "private", name))


# --- the database ----------------------------------------------------------
#
# teams        one row per team      key: competition + team
#   last_submitted_at, used, best_submission_id, best_score, best_files
# submissions  one row per attempt   key: id
#   competition, team, files (S3 folder), status, submitted_at, ip, browser,
#   finished_at, error, score, details, seconds, memory_mb

class Database:
    def __init__(self, competition, team):
        db = boto3.resource("dynamodb", region_name=REGION)
        self.teams = db.Table(os.environ["TEAMS_TABLE"])
        self.submissions = db.Table(os.environ["SUBMISSIONS_TABLE"])
        self.key = {"competition": competition, "team": team}

    def reserve(self, rules):
        """Check both limits and take a slot, in one move so two requests can't both pass."""
        now, wait = int(time.time()), int(rules["every_minutes"] * 60)
        try:
            self.teams.update_item(
                Key=self.key,
                UpdateExpression="SET last_submitted_at = :now ADD used :one",
                ConditionExpression="(attribute_not_exists(last_submitted_at) OR last_submitted_at <= :before)"
                                    " AND (attribute_not_exists(used) OR used < :max)",
                ExpressionAttributeValues={":now": now, ":before": now - wait, ":one": 1,
                                           ":max": rules["max_total"]})
        except ClientError as e:
            if e.response["Error"]["Code"] != "ConditionalCheckFailedException":
                raise
            row = self.teams.get_item(Key=self.key, ConsistentRead=True)["Item"]
            if row["used"] >= rules["max_total"]:
                raise Rejected(f"Your team has used all {rules['max_total']} submissions.") from None
            left = max(1, int(row["last_submitted_at"]) + wait - now)
            parts = [(left // 60, "minute"), (left % 60, "second")]
            text = " ".join(f"{n} {unit}{'s' * (n != 1)}" for n, unit in parts if n)
            raise Rejected(f"Wait {text} before you submit again.") from None

    def give_back(self, reset_wait=False):
        """Only scored submissions count towards the total."""
        self.teams.update_item(
            Key=self.key, ExpressionAttributeValues={":minus": -1},
            UpdateExpression="ADD used :minus" + (" REMOVE last_submitted_at" if reset_wait else ""))

    def start(self, event, folder):
        self.submissions.put_item(
            Item={"id": event["id"], **self.key, "files": folder, "status": "running",
                  "submitted_at": int(time.time()), "ip": event.get("ip", ""),
                  "browser": event.get("browser", "")[:300]},
            ConditionExpression="attribute_not_exists(id)")  # history is never overwritten

    def finish(self, id, **values):
        values["finished_at"] = int(time.time())
        names = {f"#{k}": k for k in values}
        self.submissions.update_item(
            Key={"id": id}, ExpressionAttributeNames=names,
            UpdateExpression="SET " + ", ".join(f"#{k} = :{k}" for k in values),
            ExpressionAttributeValues={f":{k}": _number(v) for k, v in values.items()})

    def save_if_best(self, id, score, folder, best):
        beats = ">" if best == "lowest" else "<"  # saved score compared to the new one
        try:
            self.teams.update_item(
                Key=self.key,
                UpdateExpression="SET best_score = :s, best_submission_id = :id, best_files = :f",
                ConditionExpression=f"attribute_not_exists(best_score) OR best_score {beats} :s",
                ExpressionAttributeValues={":s": _number(score), ":id": id, ":f": folder})
            return True
        except ClientError as e:
            if e.response["Error"]["Code"] == "ConditionalCheckFailedException":
                return False
            raise


def _number(value):  # DynamoDB refuses floats
    return Decimal(repr(value)) if isinstance(value, float) else value


# --- running the steps -----------------------------------------------------

class Grading:
    def __init__(self, rules, event):
        self.rules, self.id, self.names = rules, event["id"], event["files"]
        self.bucket = os.environ["BUCKET"]
        self.folder = f"submissions/{event['id']}"
        self.s3 = boto3.client(
            "s3", region_name=REGION, config=Config(signature_version="s3v4"),
            endpoint_url=os.environ.get("S3_ENDPOINT", f"https://s3.{REGION}.amazonaws.com"))
        # wait as long as a step can take, and never silently run a submission twice
        self.lam = boto3.client("lambda", region_name=REGION, config=Config(
            read_timeout=900, retries={"total_max_attempts": 1}))

    def size(self, key):
        return self.s3.head_object(Bucket=self.bucket, Key=key)["ContentLength"]

    def link(self, action, key):
        return self.s3.generate_presigned_url(
            action, Params={"Bucket": self.bucket, "Key": key}, ExpiresIn=LINK_SECONDS)

    def call_runner(self, step, number, input_key, output_key):
        # a new ID every time makes AWS use a new machine, so no two runs ever share one
        # (the runner must have been created with tenant isolation on)
        isolated = self.rules["runner"].get("isolation", True)
        fresh = {"TenantId": f"{self.id}-{number}"} if isolated else {}
        try:
            response = self.lam.invoke(
                FunctionName=os.environ["RUNNER_FUNCTION_NAME"], **fresh,
                Payload=json.dumps({
                    "file": step["file"], "call": step["call"], "returns": step["returns"],
                    "team_files": [{"name": n, "read_link": self.link("get_object", f"{self.folder}/files/{n}")}
                                   for n in self.names],
                    "input": {"name": os.path.basename(input_key),
                              "read_link": self.link("get_object", input_key)},
                    "write_link": self.link("put_object", output_key),
                    "limits": {k: self.rules["runner"][k] for k in ("seconds", "memory_mb", "max_output_mb")},
                }).encode())
        except ClientError as e:
            if e.response["Error"]["Code"] == "TooManyRequestsException":
                raise Busy("Too many submissions are running right now, so try again in a minute.") from None
            raise
        reply = json.loads(response["Payload"].read())
        if response.get("FunctionError"):
            print("runner crashed:", self.id, reply)
            raise Rejected(f"{step['file']} crashed the runner")
        self.s3.put_object(Bucket=self.bucket, Key=f"{self.folder}/printed/step-{number}.txt",
                           Body=reply["printed"].encode())
        if not reply["ok"]:
            raise Rejected(reply["error"])
        return {"call": step["call"], "seconds": reply["seconds"], "memory_mb": reply["memory_mb"]}

    def run(self, tmp):
        limit = self.rules["runner"]["max_output_mb"] * 1048576
        upload_bytes = sum(self.size(f"{self.folder}/files/{n}") for n in self.names)
        keys, local, runs = {}, {}, []

        def fetch(name, key):
            keys[name] = key
            local[name] = os.path.join(tmp, f"{len(local)}{os.path.splitext(key)[1]}")
            self.s3.download_file(self.bucket, key, local[name])

        for number, step in enumerate(self.rules["steps"], 1):
            source = step["in"]
            if source not in keys:  # a data file, not an earlier step's result
                fetch(source, f"competitions/{self.rules['name']}/{source}")
            output_key = f"{self.folder}/results/{step['out']}.jsonl"
            runs.append(self.call_runner(step, number, keys[source], output_key))
            if self.size(output_key) > limit:
                raise Rejected("the results are too large")
            fetch(step["out"], output_key)
            check_results(local[step["out"]], step, sum(1 for _ in read_dictionaries(local[source])))
        return Submission(local, runs, upload_bytes, self.rules["scoring"].get("settings") or {})


def run_score(submission):
    import score  # written by the organizers, packaged with this Lambda
    try:
        result = score.score(submission)
    except (ValueError, ArithmeticError) as e:
        raise Rejected(f"could not score this: {e}") from None
    value = float(result["score"])
    if not math.isfinite(value) or abs(value) > 1e100:
        raise Rejected("the score is out of range")
    return 0.0 if abs(value) < 1e-100 else value, {k: v for k, v in result.items() if k != "score"}


def handler(event, context):
    # {"id", "team", "files": [names], "ip", "browser"}; the files are already in S3
    with open(os.path.join(HERE, "competition.json")) as f:  # made from competition.yaml on deploy
        rules = json.load(f)
    db = Database(rules["name"], event["team"])
    try:
        db.reserve(rules["submissions"])
    except Rejected as e:
        return {"id": event["id"], "status": "limited", "error": str(e)}

    grading = Grading(rules, event)
    db.start(event, f"{grading.folder}/files/")  # on record before any of their code runs
    try:
        with tempfile.TemporaryDirectory() as tmp:
            submission = grading.run(tmp)
            score, details = run_score(submission)
    except Rejected as e:
        db.give_back()
        db.finish(event["id"], status="failed", error=str(e))
        return {"id": event["id"], "status": "failed", "error": str(e)}
    except Exception as e:
        db.give_back(reset_wait=True)
        db.finish(event["id"], status="our_error", error=f"{type(e).__name__}: {e}"[:1000])
        if isinstance(e, Busy):
            return {"id": event["id"], "status": "busy", "error": str(e)}
        raise

    db.finish(event["id"], status="scored", score=score, details=json.dumps(details),
              seconds=submission.seconds, memory_mb=submission.memory_mb)
    best = db.save_if_best(event["id"], score, f"{grading.folder}/files/", rules["scoring"]["best"])
    return {"id": event["id"], "status": "scored", "score": score, "new_best": best, "details": details,
            "seconds": round(submission.seconds, 3), "memory_mb": submission.memory_mb,
            "upload_mb": round(submission.upload_mb, 4)}
