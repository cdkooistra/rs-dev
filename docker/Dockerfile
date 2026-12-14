# 'latest' tracks the newest Ubuntu LTS
ARG UBUNTU_VERSION=latest
FROM ubuntu:${UBUNTU_VERSION}

# Optional apt mirror, e.g. http://nl.archive.ubuntu.com/ubuntu
ARG UBUNTU_MIRROR=

LABEL org.opencontainers.image.description="ResourceSpace development image"

ENV DEBIAN_FRONTEND="noninteractive"

RUN if [ -n "$UBUNTU_MIRROR" ]; then \
    sed -i "s|http://archive.ubuntu.com/ubuntu|$UBUNTU_MIRROR|g" /etc/apt/sources.list.d/ubuntu.sources; \
    fi

RUN apt-get update && apt-get install -y \
    nano imagemagick apache2 subversion ghostscript antiword poppler-utils \
    libimage-exiftool-perl cron postfix wget php php-apcu php-curl php-dev \
    php-gd php-intl php-mysqlnd php-mbstring php-xml php-zip libapache2-mod-php \
    ffmpeg libopencv-dev python3-opencv python3 python3-pip \
    && apt-get clean \
    && rm -rf /var/lib/apt/lists/*

RUN for ini in /etc/php/*/apache2/php.ini; do \
    sed -i -e "s/upload_max_filesize\s*=\s*2M/upload_max_filesize = 100M/" \
    -e "s/post_max_size\s*=\s*8M/post_max_size = 100M/" \
    -e "s/max_execution_time\s*=\s*30/max_execution_time = 300/" \
    -e "s/memory_limit\s*=\s*128M/memory_limit = 1G/" "$ini"; \
    done

RUN printf '<Directory /var/www/>\n\tOptions FollowSymLinks\n</Directory>\n' \
    >> /etc/apache2/sites-enabled/000-default.conf

ADD cronjob /etc/cron.daily/resourcespace

WORKDIR /var/www/html

# Declared here, not at the top: a changed build arg invalidates every RUN
# after its declaration, and a new upstream revision should only redo the
# checkout, not the apt install above.
# ResourceSpace SVN release branch, e.g. 11.0 (always passed by compose)
ARG RS_VERSION
# SVN revision of that branch (passed by rs-dev); pins the checkout
ARG RS_REVISION=
RUN echo "ResourceSpace ${RS_VERSION} r${RS_REVISION}" \
    && rm -f index.html \
    && svn co -q ${RS_REVISION:+-r "$RS_REVISION"} \
       "https://svn.resourcespace.com/svn/rs/releases/${RS_VERSION}" . \
    && mkdir -p filestore && chmod 777 filestore \
    && chmod -R 777 include/

COPY entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh

CMD ["/entrypoint.sh"]
