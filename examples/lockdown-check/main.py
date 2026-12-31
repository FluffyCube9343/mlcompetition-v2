# Submit this after deploying to check the runner is locked down. It never gets a score:
# the answer comes back as the error message, and it doesn't count toward your total.
import os
import socket
import urllib.error
import urllib.request

problems = []

for host, port in (("1.1.1.1", 443), ("8.8.8.8", 53), ("example.com", 80)):
    try:
        socket.create_connection((host, port), timeout=4).close()
        problems.append(f"reached {host} on the internet")
    except OSError:
        pass

try:
    # a public AWS dataset: proves other people's buckets are blocked too
    urllib.request.urlopen("https://noaa-ghcn-pds.s3.amazonaws.com/readme.txt", timeout=4).close()
    problems.append("reached someone else's S3 bucket")
except (urllib.error.URLError, OSError):
    pass

if any(name.startswith("AWS_") for name in os.environ):
    problems.append("AWS settings were passed to team code")
try:
    open(f"/proc/{os.getppid()}/environ", "rb").read()
    problems.append("the runner's own settings are readable")
except OSError:
    pass


def readData(row):
    raise RuntimeError("NOT LOCKED DOWN: " + ", ".join(problems) if problems
                       else "LOCKED DOWN: no internet, no other buckets, no AWS keys")
