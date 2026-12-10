# shared proxy settings for nginx.demo.conf
proxy_http_version 1.1; proxy_set_header Connection "";
proxy_set_header Host $host;
proxy_set_header X-Forwarded-For $remote_addr;    # one hop: the (real-IP-resolved) client address
proxy_set_header X-Forwarded-Proto $scheme;
proxy_read_timeout 60s;
