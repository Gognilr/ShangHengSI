FROM postgres:16.15

# 当前 PGDG 索引只保留最新包。签名归档仓库提供已锁定的 pgvector 版本。
# 归档源只用于这个扩展，不替换 PostgreSQL、数据目录或入口。
RUN set -eux; \
    apt-get update -o APT::Update::Error-Mode=any; \
    apt-get install -y --no-install-recommends ca-certificates; \
    printf '%s\n' 'deb [signed-by=/usr/local/share/keyrings/postgres.gpg.asc] https://apt-archive.postgresql.org/pub/repos/apt trixie-pgdg-archive main' > /etc/apt/sources.list.d/pgdg-archive.list; \
    printf '%s\n' 'Package: postgresql-16-pgvector' 'Pin: origin apt-archive.postgresql.org' 'Pin-Priority: 100' '' 'Package: *' 'Pin: origin apt-archive.postgresql.org' 'Pin-Priority: -1' > /etc/apt/preferences.d/pgdg-archive; \
    apt-get update -o APT::Update::Error-Mode=any; \
    apt-get install -y --no-install-recommends postgresql-16-pgvector=0.8.7-1.pgdg13+1; \
    rm -f /etc/apt/sources.list.d/pgdg-archive.list /etc/apt/preferences.d/pgdg-archive; \
    rm -rf /var/lib/apt/lists/*
