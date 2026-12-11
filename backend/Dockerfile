
FROM python:3.12-slim-bookworm

# Install Java JDK and C/C++ compilers
RUN apt-get update && apt-get install -y --no-install-recommends \
    openjdk-17-jdk-headless \
    gcc \
    g++ \
    make \
    && apt-get clean \
    && rm -rf /var/lib/apt/lists/*

# Create a non-root user
RUN useradd --create-home --shell /bin/bash coder \
    && mkdir -p /workspace \
    && chown -R coder:coder /workspace

WORKDIR /workspace

# Verify installed programming environments
RUN python --version \
    && javac -version \
    && java -version \
    && gcc --version

USER coder

CMD ["python", "--version"]
