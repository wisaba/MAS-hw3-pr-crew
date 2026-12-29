FROM public.ecr.aws/docker/library/python:3.11-slim
RUN pip install --no-cache-dir pytest==8.3.3 && useradd --uid 1000 --create-home runner
USER 1000:1000
WORKDIR /workspace
ENV PYTHONDONTWRITEBYTECODE=1 PYTEST_DISABLE_PLUGIN_AUTOLOAD=1
CMD ["python", "-m", "pytest", "tests", "-q", "-p", "no:cacheprovider"]
