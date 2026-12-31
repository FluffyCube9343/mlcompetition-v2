# Competition Infrastructure v2

Custom competition infrastructure allowing custom scoring and weighting (e.g. resource constraining)

## Architecture

```
participant's browser
   |  picks files, types a team name
   v
website  (submission-service, ECS Fargate)
   |  saves the files to S3, then calls the grader
   v
grader   (grader-lambda)  <-->  DynamoDB: teams, submissions
   |  follows the steps in competition.yaml, one runner call per step
   |  holds the answers, and never runs participant code
   v
runner   (runner-lambda, a new machine for every run)
      no internet, no AWS access, only temporary links to that step's files
```

Everything about a competition is in `competition.yaml`, `data/`, `private/` and
`grader-lambda/score.py`. The rest is the same for every competition.

## Main Logic

I'd want to have a competition infrastructure that supports:
- flexibility accross multiple formats
- participants cannot impact score functionality
- infrastructure can stay life and serve as many people as the ML@UVA club has 

This implies an architecture with two services on each submission. One runs the participant code in as isolated of infrasturcture as possible to ensure that executing arbitrary Python code doesn't do much to the compute infrastructure (the "runner"). The other feeds in data to the participant code and writes down the score (the "grader")

Additionally, it should also support **other kinds of files** (e.g. weight files) while also not allowing security breaches (as standard practice like kaggle/similar sites do). 

## Participant contract

A competition's YAML names the file and function participants write. For limited resources
that's a `main.py` with a `readData` function:

```python
def readData(row):
    return {"prediction": 0.5}
```

- The function is called once per row of the input, and gets the row as a dictionary.
- It returns a dictionary with the keys listed under `returns` in the YAML.
- Code outside the function runs once at the start, so load models there. Uploaded files
  open by name, like `open("weights.json")`.

## Deploy

You need an AWS account, a recent AWS CLI (signed in), Docker running, and Python 3 with
`pip install pyyaml`.

```bash
python3 tools/split_dataset.py my_dataset.csv   # makes train.csv, data/ and private/
python3 tools/config.py                         # checks competition.yaml
./deploy.sh                                     # grader, runner, database, storage
./deploy-web.sh                                 # website, prints its address
```

Then submit `examples/lockdown-check/main.py` on the website. The message it comes back
with should start with "LOCKED DOWN".

- After changing the YAML, data, answers or `score.py`, run both deploy scripts again.
- `./kill-web.sh` takes the website down, which is the part that costs money while idle.
- `./killall.sh` removes the rest but keeps scores and submission history.
- `private/` holds the answers and is ignored by git. Keep your own backup.

Previously this repository used to serve well for ML@UVA's limited resources competition; however, I'm looking to expand this to become more of a general purpose competition hosting.

## Data

For standard kaggle style competitions, data is given as any other competition: train inputs/outputs are given and so are test inputs. Test outputs are hidden for the purpose of answer checking:

```
data/train/train_inputs.csv     
data/train/train_answers.csv    
data/test/test_inputs.csv     
private/test_answers.csv      
```
