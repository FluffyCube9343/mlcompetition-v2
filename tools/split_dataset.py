"""Split a labelled CSV into the files a competition needs.

    python3 tools/split_dataset.py my_dataset.csv [--test 0.4] [--seed 1]

data/train/train_inputs.csv    give these two to teams, to build their models
data/train/train_answers.csv
data/test/test_inputs.csv      what their code gets when it runs
private/test_answers.csv       what score.py checks against

Row 1 of each answers file goes with row 1 of its inputs file, and so on.
Running this again replaces all four files with a new shuffle.
"""
import argparse
import csv
import pathlib
import random

ROOT = pathlib.Path(__file__).resolve().parent.parent
ANSWER = "label"


def write(name, columns, rows):
    path = ROOT / name
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="") as f:
        out = csv.DictWriter(f, columns, extrasaction="ignore")
        out.writeheader()
        out.writerows(rows)
    print(f"{name}: {len(rows)} rows")


parser = argparse.ArgumentParser()
parser.add_argument("dataset")
parser.add_argument("--test", type=float, default=0.4, help="share of rows used for testing")
parser.add_argument("--seed", type=int, default=None, help="makes the shuffle repeatable")
args = parser.parse_args()

with open(args.dataset, encoding="utf-8-sig", newline="") as f:
    reader = csv.DictReader(f)
    columns, rows = list(reader.fieldnames or []), list(reader)
if ANSWER not in columns:
    raise SystemExit(f"the dataset needs a '{ANSWER}' column")
random.Random(args.seed).shuffle(rows)
cut = round(len(rows) * args.test)
if not 0 < cut < len(rows):
    raise SystemExit("--test has to leave at least one row for training and one for testing")
test, train = rows[:cut], rows[cut:]

inputs = [c for c in columns if c != ANSWER]
write("data/train/train_inputs.csv", inputs, train)
write("data/train/train_answers.csv", [ANSWER], train)
write("data/test/test_inputs.csv", inputs, test)
write("private/test_answers.csv", [ANSWER], test)
