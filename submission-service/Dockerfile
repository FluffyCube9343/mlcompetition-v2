# The website. deploy-web.sh passes the competition in as a setting, so this image
# is the same for every competition.
FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app.py index.html ./
EXPOSE 80
# threads: each submission holds a connection open while it's graded
CMD ["gunicorn", "--bind", "0.0.0.0:80", "--threads", "64", "--timeout", "900", "app:app"]
