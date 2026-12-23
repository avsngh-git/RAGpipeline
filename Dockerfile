FROM condaforge/miniforge3:26.7.2-0@sha256:eeb947cc87d61d46820b123bd7c26e1cbdc4b182ff7d0331e501a32a936b82e3

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    CONDA_ENV=/opt/conda/envs/research-platform

WORKDIR /app

RUN apt-get update \
    && apt-get install --yes --only-upgrade \
        apt libapt-pkg6.0t64 libbrotli1 libc-bin libc6 libssl3t64 login openssl passwd \
    && rm -rf /var/lib/apt/lists/* \
    && conda install --yes --name base --override-channels -c conda-forge \
        conda=26.9.2 \
        msgpack-python=1.2.4 \
        brotli-python=1.2.1 \
        urllib3=2.8.0 \
    && conda remove --yes --name base --force pip py-rattler conda-rattler-solver \
    && conda clean --all --yes

COPY environment-serving-linux-64.lock /tmp/environment-serving-linux-64.lock
COPY requirements-serving.txt ./requirements-serving.txt
RUN conda create --yes --prefix "${CONDA_ENV}" --file /tmp/environment-serving-linux-64.lock \
    && conda clean --all --yes

ENV PATH="${CONDA_ENV}/bin:${PATH}"

COPY pyproject.toml README.md requirements-bm25s.txt requirements-langgraph.txt ./
COPY src ./src
COPY benchmarks/phase2/acceptance-v1.toml \
     benchmarks/phase2/acceptance-v8.toml \
     benchmarks/phase2/acceptance-v9.toml \
     benchmarks/phase2/acceptance-v14.toml \
     benchmarks/phase2/active-profile.toml \
     benchmarks/phase2/bm25-profile-v1.toml \
     benchmarks/phase2/e5-small-v2-filtered-index-v1.json \
     benchmarks/phase2/frozen-profile-v1.toml \
     benchmarks/phase2/frozen-profile-v8.toml \
     benchmarks/phase2/frozen-profile-v9.toml \
     benchmarks/phase2/frozen-profile-v10.toml \
     benchmarks/phase2/frozen-profile-v10-qdrant.toml \
     benchmarks/phase2/hybrid-e5-profile-v1.toml \
     ./benchmarks/phase2/
COPY configs/phase35-generation-index-lexical.example.json ./configs/
COPY migrations ./migrations
ENV RESEARCH_PLATFORM_MIGRATIONS_DIR=/app/migrations

RUN python -m pip install --no-deps --require-hashes -r requirements-bm25s.txt \
    && python -m pip install --no-deps --require-hashes -r requirements-serving.txt \
    && python -m pip install --no-deps --require-hashes -r requirements-langgraph.txt \
    && python -m pip install --no-build-isolation --no-deps .

RUN conda remove --yes --prefix "${CONDA_ENV}" --force pip \
    && conda clean --all --yes

EXPOSE 8000

CMD ["python", "-m", "uvicorn", "research_platform.api.app:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000"]
