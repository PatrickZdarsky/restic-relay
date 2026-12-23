FROM python:3.13-alpine
RUN apk add --no-cache restic openssh-client && adduser -D -u 3000 relay && mkdir /data && chown relay:relay /data
WORKDIR /app
COPY app.py .
COPY static ./static
USER relay
ENV HOME=/home/relay PYTHONUNBUFFERED=1
EXPOSE 8080
CMD ["python", "app.py"]
