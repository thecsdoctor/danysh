# dany.sh all-in-one: nginx (static site + UA split + SSI) and the python
# geo/weather/visitor sidecar in ONE container (merged from the old
# danysh + danysh-geo pair). The sidecar talks loopback only.
FROM nginx:alpine

RUN apk add --no-cache python3

COPY geo.py /geo.py
COPY entrypoint.sh /entrypoint.sh
# visitor counter lives on the visitors volume; a fresh volume inherits this owner
RUN mkdir -p /data && chown nobody:nobody /data && chmod +x /entrypoint.sh

EXPOSE 80
CMD ["/entrypoint.sh"]
