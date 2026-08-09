FROM python:3-alpine
COPY geo.py /geo.py
# visitor counter lives here (named volume); a fresh volume inherits this owner
RUN mkdir -p /data && chown nobody:nobody /data
USER nobody
EXPOSE 8000
CMD ["python3", "/geo.py"]
