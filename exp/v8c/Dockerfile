FROM codemotion-base:4980b80908d8
USER root
RUN rm -f /opt/lwm-kit-v6e/tools/eval_batch.sh /opt/lwm-kit-v6e/tools/watch_v3prod.sh /opt/lwm-kit-v6e/tools/mkpool_strict.py /opt/lwm-kit-v6e/tools/export_strict.sh
COPY whitebox_runtime/ /opt/whitebox/whitebox_runtime/
COPY lwm-kit-v6e/ /opt/lwm-kit-v6e/
COPY media2threejs/ /opt/skills/media2threejs/
USER node
ENV CAPTURE_RETAIN_EXCHANGES=0
RUN test -x /usr/local/bin/whitebox-render && test -f /opt/lwm-kit/tools/precheck.py && test -d /opt/skills/media2threejs/templates/vite-threejs/node_modules
