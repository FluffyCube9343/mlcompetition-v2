FROM public.ecr.aws/lambda/python:3.12

# what teams can import; the same list as runner.packages in competition.yaml
ARG PACKAGES="numpy pandas scikit-learn"
RUN pip install --no-cache-dir $PACKAGES

COPY lambda_function.py wrapper.py ${LAMBDA_TASK_ROOT}/
CMD ["lambda_function.handler"]
