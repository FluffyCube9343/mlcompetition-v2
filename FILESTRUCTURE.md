# File Structure

## Data

For standard kaggle style competitions, data is given as any other competition: train inputs/outputs are given and so are test inputs. Test outputs are hidden for the purpose of answer checking:

```
data/train/train_inputs.csv     what teams train on
data/train/train_answers.csv    the answers for the training inputs
data/test/test_inputs.csv       what a team's code gets when it runs
private/test_answers.csv        the answers for the test inputs, only the grader gets these
```

Other kinds of competitions can use any .csv or .json file in data/, as long as competition.yaml points to it.

## Examples

Submissions you can upload to try things out:

```
examples/limited-resources/main.py    a small linear model, use it to check that scoring works
examples/lockdown-check/main.py       tries to reach the internet from the runner, should come back with "LOCKED DOWN"
```

## Grader Lambda

Runs the steps in competition.yaml, scores the results and saves them to the database. It never runs any participant code:

```
grader-lambda/lambda_function.py    the grader itself, same for every competition
grader-lambda/score.py              the scoring formula, rewrite this for each competition
```

## Runner Lambda

Runs the participant code, with no internet and no AWS access:

```
runner-lambda/lambda_function.py    downloads the files, enforces the time and memory limits, uploads the results
runner-lambda/wrapper.py            loads the participant's file and calls their function once per row
runner-lambda/Dockerfile            installs the packages participants can import
```

## Submission Service

The website where teams submit and see the leaderboard:

```
submission-service/app.py              checks uploads, saves them to S3 and calls the grader
submission-service/index.html          the page itself, filled in from competition.yaml
submission-service/requirements.txt    packages the website needs
submission-service/Dockerfile          builds the website's container
```

## Tools

```
tools/config.py            will check competition.yaml to check for any mistakes
tools/split_dataset.py     will split a dataset into train and test, and answers and inputs
tools/package_grader.py    not ran by you, ran by deploy.sh instead to build the grader lambda's zip
```
