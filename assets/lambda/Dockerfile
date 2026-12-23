FROM public.ecr.aws/lambda/python:3.13-arm64

COPY --from=ghcr.io/astral-sh/uv:0.13.15 /uv /uvx /bin/

RUN dnf update -y && dnf install -y git libicu-devel gcc gcc-c++

COPY pyproject.toml uv.lock ./

# Install the locked packages into the image's python
RUN uv export --frozen --no-dev --no-emit-project | uv pip install --system -r -

# Lots of trouble with newer pyicus on Amazon Linux
RUN uv pip install --system "pyicu"

COPY . .

# Set the CMD to your handler (could also be done as a parameter override outside of the Dockerfile)
CMD [ "lambda-handlers.apig_wsgi_handler" ]
