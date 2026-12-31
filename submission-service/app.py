# The website. Shows the page, checks uploads, saves them to S3 and asks the grader
# to score them. Everything about the competition comes from the COMPETITION setting,
# which is the output of: python3 tools/config.py --json
#
# It can add files to S3, call the grader and read the teams table. Nothing else.

import json
import os
import re
import uuid

import boto3
from botocore.config import Config
from flask import Flask, jsonify, render_template, request

RULES = json.loads(os.environ["COMPETITION"])
UPLOAD = RULES["upload"]
NEEDED = list(dict.fromkeys(s["file"] for s in RULES["steps"]))
FILE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}")
REGION = os.environ.get("AWS_REGION", "us-east-1")

app = Flask(__name__, template_folder=os.path.dirname(os.path.abspath(__file__)))
app.json.sort_keys = False  # show score.py's details in the order it gives them
app.config["MAX_CONTENT_LENGTH"] = int(UPLOAD["max_mb"] * 1048576) + 1048576

s3 = boto3.client("s3", region_name=REGION)
dynamo = boto3.client("dynamodb", region_name=REGION)
# wait for slow submissions, and never send one twice
grader = boto3.client("lambda", region_name=REGION,
                      config=Config(read_timeout=900, retries={"total_max_attempts": 1}))


@app.get("/health")
def health():
    return {"ok": True}


@app.get("/")
def page():
    return render_template("index.html", c=RULES, needed=NEEDED)


@app.get("/leaderboard")
def leaderboard():
    rows, start = [], {}
    while start is not None:
        reply = dynamo.query(
            TableName=os.environ["TEAMS_TABLE"], KeyConditionExpression="competition = :c",
            ExpressionAttributeValues={":c": {"S": RULES["name"]}}, **start)
        rows += [{"team": r["team"]["S"], "score": float(r["best_score"]["N"])}
                 for r in reply["Items"] if "best_score" in r]
        last = reply.get("LastEvaluatedKey")
        start = {"ExclusiveStartKey": last} if last else None
    rows.sort(key=lambda r: r["score"], reverse=RULES["scoring"]["best"] == "highest")
    return jsonify(rows)


def problem(message, status=400):
    return jsonify({"status": "refused", "error": message}), status


@app.errorhandler(413)
def too_big(_):
    return problem(f"Your files add up to more than {UPLOAD['max_mb']} MB.", 413)


@app.errorhandler(500)
def broken(_):
    return jsonify({"status": "our_error"}), 500


def read_files(uploads):
    """Returns ({name: bytes}, None), or (None, what's wrong)."""
    files = {}
    for u in uploads:
        name = u.filename or ""
        if not FILE_NAME.fullmatch(name):
            return None, f"Rename {name!r} so it only has letters, digits, dots, dashes and underscores."
        if name in files:
            return None, f"You added {name} twice."
        if os.path.splitext(name)[1].lower() not in UPLOAD["allow"]:
            return None, f"{name} isn't a file type we accept. You can send {', '.join(UPLOAD['allow'])}."
        files[name] = u.read()
    if len(files) > UPLOAD["max_files"]:
        return None, f"You can send up to {UPLOAD['max_files']} files."
    missing = [n for n in NEEDED if n not in files]
    if missing:
        return None, f"You still need to add {' and '.join(missing)}."
    if sum(map(len, files.values())) > UPLOAD["max_mb"] * 1048576:
        return None, f"Your files add up to more than {UPLOAD['max_mb']} MB."
    return files, None


@app.post("/submit")
def submit():
    team = " ".join((request.form.get("team") or "").split())
    if not team or len(team) > 40 or not team.isprintable():
        return problem("Enter a team name of up to 40 characters.")
    files, wrong = read_files(request.files.getlist("files"))
    if wrong:
        return problem(wrong)

    id = uuid.uuid4().hex
    try:
        for name, data in files.items():
            s3.put_object(Bucket=os.environ["BUCKET"], Key=f"submissions/{id}/files/{name}", Body=data)
        reply = grader.invoke(FunctionName=os.environ["GRADER_FUNCTION_NAME"], Payload=json.dumps({
            "id": id, "team": team, "files": sorted(files), "ip": request.remote_addr or "",
            "browser": request.headers.get("User-Agent", "")}).encode())
        result = json.loads(reply["Payload"].read())
        if reply.get("FunctionError"):
            raise RuntimeError(result)
        row = dynamo.get_item(
            TableName=os.environ["TEAMS_TABLE"], ConsistentRead=True,
            Key={"competition": {"S": RULES["name"]}, "team": {"S": team}}).get("Item", {})
    except Exception:
        app.logger.exception("submission %s broke", id)
        return jsonify({"status": "our_error", "id": id}), 502
    if "best_score" in row:
        result["best"] = float(row["best_score"]["N"])
    result["left"] = max(0, RULES["submissions"]["max_total"] - int(row.get("used", {}).get("N", 0)))
    return jsonify(result)


if __name__ == "__main__":
    app.run(port=8080)
