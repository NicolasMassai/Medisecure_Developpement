FROM php:8.2-cli

# Installer les dépendances système
RUN apt-get update && apt-get install -y \
    git \
    unzip \
    zip \
    libicu-dev \
    libxml2-dev \
    && docker-php-ext-install intl pdo pdo_mysql

# Installer Xdebug
RUN pecl install xdebug \
    && docker-php-ext-enable xdebug

# Configurer Xdebug pour la couverture
RUN echo "xdebug.mode=coverage" >> /usr/local/etc/php/conf.d/xdebug.ini \
    && echo "xdebug.start_with_request=no" >> /usr/local/etc/php/conf.d/xdebug.ini

# Installer Composer
COPY --from=composer:2.6 /usr/bin/composer /usr/bin/composer

# Répertoire de travail
WORKDIR /app

# Copier le code
COPY . /app

# Installer les dépendances
RUN composer install --no-interaction

# Lancer PHPUnit avec le coverage
CMD ["vendor/bin/phpunit", "--coverage-html", "coverage/html", "--coverage-clover", "coverage/clover.xml"]
