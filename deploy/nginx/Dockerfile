FROM nginx:1.30-alpine
RUN apk add --no-cache openssl
COPY nginx.conf.template /etc/nginx/templates/default.conf.template
COPY entrypoint.sh /montage-entrypoint.sh
RUN chmod +x /montage-entrypoint.sh && rm -f /etc/nginx/conf.d/default.conf
ENTRYPOINT ["/montage-entrypoint.sh"]
