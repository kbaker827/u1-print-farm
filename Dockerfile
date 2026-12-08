FROM python:3.12-slim
WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY u1farm ./u1farm
# tzdata: the TZ variable (quiet hours, times shown) needs the time zone files
RUN apt-get update && apt-get install -y --no-install-recommends tzdata \
    && rm -rf /var/lib/apt/lists/* \
    && pip install --no-cache-dir . \
    && useradd --create-home farm && mkdir /data && chown farm /data
USER farm
ENV U1FARM_HOST=0.0.0.0 U1FARM_DATA=/data
VOLUME /data
EXPOSE 8420
CMD ["u1farm"]
