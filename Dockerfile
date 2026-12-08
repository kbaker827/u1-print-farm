FROM python:3.12-slim
WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY u1farm ./u1farm
RUN apt-get update && apt-get install -y --no-install-recommends tzdata \n    && rm -rf /var/lib/apt/lists/* \n    && pip install --no-cache-dir . && useradd --create-home farm && mkdir /data && chown farm /data
USER farm
ENV U1FARM_HOST=0.0.0.0 U1FARM_DATA=/data
VOLUME /data
EXPOSE 8420
CMD ["u1farm"]
