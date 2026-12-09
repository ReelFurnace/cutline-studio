FROM python:3.12-slim-bookworm
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg util-linux ca-certificates fonts-dejavu-core \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --system --uid 10001 cutline && install -d -o cutline -g cutline /data
LABEL io.reelfurnace.cutline.admission-lock="1" io.reelfurnace.cutline.account-budget="1" io.reelfurnace.cutline.budget-contract="1" io.reelfurnace.cutline.asset-history="1"
WORKDIR /app
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt
COPY cutline/ ./cutline/
COPY web/ ./web/
USER 10001:10001
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
EXPOSE 8078
CMD ["python","-m","cutline.server","--host","0.0.0.0","--data","/data"]



