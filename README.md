# Competition Infrastructure v2

Custom competition infrastructure allowing custom scoring and weighting (e.g. resource constraining)

## Architecture

```
participant's browser
   |  GET /        -> submission page (index.html)
   |  POST /submit (team + MULTIPLE files: main.py, weights.h5, ...)
   v
submission-service  (Docker, ECS/EC2)   IAM: invoke grader ONLY
   |  invoke (RequestResponse)
   v
grader-lambda       (zip Lambda)        IAM: DynamoDB PutItem on scores
   |  ONE invoke, dataset + files in payload   table + invoke runner ONLY
   v
runner-lambda       (container image)   IAM: NOTHING (logs only)
   |  writes all files to /tmp/submission, cds there,
   |  execs main.py, calls readData(row) per row
   v
grader tallies -> composite score -> DynamoDB (best score kept)
```

## Main Logic

I'd want to have a competition infrastructure that supports:
- flexibility accross multiple formats
- participants cannot impact score functionality
- infrastructure can stay life and serve as many people as the ML@UVA club has 

This implies an architecture with two services on each submission. One runs the participant code in as isolated of infrasturcture as possible to ensure that executing arbitrary Python code doesn't do much to the compute infrastructure (the "runner"). The other feeds in data to the participant code and writes down the score (the "grader")

Additionally, it should also support **other kinds of files** (e.g. weight files) while also not allowing security breaches (as standard practice like kaggle/similar sites do). 

## Participant contract

See `examples/` (`main.py` + `coefficients.json`):

- **main.py**: Every participant should have a main.py. This is the first thing the runner lambda looks for and runs.
- readData(row): A mostly required method, for competition purposes this is the main function that reads a row of data (can be any data format, as flexibly specified in a competition) and should return a response related to that data. 
- A few additional functions on reading/parsing data depending on the competition, but those aren't required accross ALL formats of competitions. 

Previously this repository used to serve well for ML@UVA's limited resources competition; however, I'm looking to expand this to become more of a general purpose competition hosting.
