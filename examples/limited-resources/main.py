# Sample submission: a linear model with weights learned from data/train/

BIAS = 0.4611
WEIGHTS = {
    "param1": 0.1685,
    "param2": -0.1418,
    "param3": 0.0895,
    "param4": 0.0035,
}


def readData(row):
    prediction = BIAS
    for name, weight in WEIGHTS.items():
        prediction += weight * row[name]
    return {"prediction": prediction}
