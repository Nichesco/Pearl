FROM nvidia/cuda:12.8.2-base-ubuntu22.04

ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends \
      ca-certificates curl jq openssl tar libgomp1 libstdc++6 ocl-icd-libopencl1 \
    && mkdir -p /etc/OpenCL/vendors \
    && echo "libnvidia-opencl.so.1" > /etc/OpenCL/vendors/nvidia.icd \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /miner

ARG OZM_URL="https://github.com/OneZeroMiner/onezerominer/releases/download/v1.8.7/onezerominer-linux-1.8.7.tar.gz"
ARG OZM_SHA256="01b5ebfcba19dbc5ae449af917831accaec8b2de7e26c813ae720fa108585a00"

RUN curl -fsSL "$OZM_URL" -o /tmp/ozm.tar.gz \
    && echo "${OZM_SHA256}  /tmp/ozm.tar.gz" | sha256sum -c - \
    && tar -xzf /tmp/ozm.tar.gz --strip-components=1 -C /miner \
    && rm -f /tmp/ozm.tar.gz \
    && chmod +x /miner/onezerominer \
    && test -x /miner/onezerominer

ARG WILDRIG_URL="https://github.com/andru-kun/wildrig-multi/releases/download/0.52.3/wildrig-multi-linux-0.52.3.tar.gz"
ARG WILDRIG_SHA256="7308c95f7c8c4c0d82aade61bb4ab3366decae2b9d04ac47b8c1dc6d1bdd2c44"

RUN curl -fsSL "$WILDRIG_URL" -o /tmp/wildrig.tar.gz \
    && echo "${WILDRIG_SHA256}  /tmp/wildrig.tar.gz" | sha256sum -c - \
    && tar -xzf /tmp/wildrig.tar.gz -C /miner wildrig-multi \
    && rm -f /tmp/wildrig.tar.gz \
    && chmod +x /miner/wildrig-multi \
    && test -x /miner/wildrig-multi

ARG WILDRIG_NG_URL="https://github.com/andru-kun/wildrig-ng/releases/download/1.0.15/wildrig-ng-linux-1.0.15.tar.gz"
ARG WILDRIG_NG_SHA256="faea341891d05d55bc6595a68df97a3963da3b048f2278d98c5d13a41b09bc0a"

RUN curl -fsSL "$WILDRIG_NG_URL" -o /tmp/wildrig-ng.tar.gz \
    && echo "${WILDRIG_NG_SHA256}  /tmp/wildrig-ng.tar.gz" | sha256sum -c - \
    && tar -xzf /tmp/wildrig-ng.tar.gz --strip-components=1 -C /miner wildrig-ng/wildrig-ng \
    && rm -f /tmp/wildrig-ng.tar.gz \
    && chmod +x /miner/wildrig-ng \
    && test -x /miner/wildrig-ng

ARG SRB_URL="https://github.com/doktor83/SRBMiner-Multi/releases/download/3.9.2/SRBMiner-Multi-3-9-2-Linux.tar.gz"
ARG SRB_SHA256="c358fea20d6ae4d48445d8ad25d8b7bd5aaf6f30270bd3f13b2b8ac3ef701a55"

RUN curl -fsSL "$SRB_URL" -o /tmp/srb.tar.gz \
    && echo "${SRB_SHA256}  /tmp/srb.tar.gz" | sha256sum -c - \
    && tar -xzf /tmp/srb.tar.gz --strip-components=1 -C /miner SRBMiner-Multi-3-9-2/SRBMiner-MULTI \
    && rm -f /tmp/srb.tar.gz \
    && chmod +x /miner/SRBMiner-MULTI \
    && test -x /miner/SRBMiner-MULTI

ARG NODARA_URL="https://downloads.nodara.network/miner/0.1.4/nodara-miner-0.1.4-lean-linux-x86_64.tar.gz"
ARG NODARA_SHA256="fe2ded698910f9afdc44c562230c925ebf4cd14b5007a1b1664f75b8f98f32e4"

RUN mkdir -p /miner/nodara /miner/models \
    && curl -fsSL "$NODARA_URL" -o /tmp/nodara.tar.gz \
    && echo "${NODARA_SHA256}  /tmp/nodara.tar.gz" | sha256sum -c - \
    && tar -xzf /tmp/nodara.tar.gz --strip-components=1 -C /miner/nodara \
    && rm -f /tmp/nodara.tar.gz \
    && test -x /miner/nodara/bin/nodara-miner

ARG PERYN_URL="https://node.peryn.ai/agent/v1/releases/0.5.30/pc-agent-linux-amd64"
ARG PERYN_SHA256="b5f6fc0deb84d7625ef754ff5a946dc0fbe6f5a204a02c0c2aa93af25a310113"

RUN curl -fsSL "$PERYN_URL" -o /miner/pc-agent \
    && echo "${PERYN_SHA256}  /miner/pc-agent" | sha256sum -c - \
    && chmod +x /miner/pc-agent \
    && test -x /miner/pc-agent

COPY entrypoint.sh /miner/entrypoint.sh
RUN sed -i 's/\r$//' /miner/entrypoint.sh && chmod +x /miner/entrypoint.sh && bash -n /miner/entrypoint.sh

ENTRYPOINT ["/miner/entrypoint.sh"]
