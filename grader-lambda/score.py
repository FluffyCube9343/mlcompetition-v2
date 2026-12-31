# sub.rows("predictions")     dictionaries from any step's `in` or `out`
# sub.answers("test_answers.csv")  dictionaries from a file in private/
# sub.seconds, sub.memory_mb, sub.upload_mb    what the submission used
# sub.settings                scoring.settings from competition.yaml
#
# returns dictionary of {'score':score} and a few other things
# ValueError to reject submission


def score(sub):
    total = count = 0
    for row, answer in zip(sub.rows("predictions"), sub.answers("test_answers.csv"), strict=True):
        guess = row["prediction"]
        if isinstance(guess, bool) or not isinstance(guess, (int, float)):
            raise ValueError("every prediction must be a number")
        if abs(guess) > 1e9:
            raise ValueError("the predictions are too far off to give a score")
        total += (guess - answer["label"]) ** 2
        count += 1
    mse = total / count

    # Everything goes in the exponent, so even a perfect model pays for its resources.
    # The best possible score is 1, and each extra point doubles it.
    resources = (
        sub.settings["per_second"] * sub.seconds
        + sub.settings["per_memory_gb"] * sub.memory_mb / 1024
        + sub.settings["per_upload_mb"] * sub.upload_mb
    )
    points = sub.settings["per_error"] * mse + resources
    if points > 300:
        raise ValueError("the predictions are too far off to give a score")
    return {"score": 2 ** points, "error": mse, "penalty": 2 ** resources}
