# Hugging Face Spaces 在线演示(Docker Space)。用法见同目录 README-deploy.md。
# 基于已发布镜像,只加托管演示需要的设置:
#   - Space 页面把应用放在 huggingface.co 的 iframe 里,允许该源嵌入;
#   - 对外地址取自 HF 运行时注入的 SPACE_HOST,不写死账号名;
#   - 公开演示禁止 API 数据源访问内网地址,请求体上限 5 MiB;
#   - workdir 对任意 uid 可写(HF 可能以 uid 1000 运行容器)。容器重启后数据复原。
FROM ghcr.io/cosmoplat-opensource/cosmo-datamind:1.1

USER root
RUN chmod -R a+rwX /app/workdir
USER datamind

ENV DATAMIND_FRAME_ANCESTORS=https://huggingface.co \
    DATAMIND_BLOCK_INTERNAL_FETCH=1 \
    DATAMIND_MAX_REQUEST_BYTES=5242880

CMD ["sh", "-c", "if [ -n \"$SPACE_HOST\" ]; then export DATAMIND_PUBLIC_ORIGIN=\"https://$SPACE_HOST\"; fi; exec gunicorn -c gunicorn.conf.py wsgi:application"]
