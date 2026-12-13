FROM alpine:3.22
RUN apk add --no-cache asterisk asterisk-sample-config \
    && mkdir -p /run/asterisk && chown asterisk /run/asterisk
COPY *.conf /etc/asterisk/
USER asterisk
CMD ["asterisk", "-fn"]
