# Запуск бота

Выполняйте команды из корня
[интеграционного репозитория](https://github.com/jpegMushrum/hikari-secretary).
Выберите Compose-файл своего окружения.

## Локальная разработка

Подготовьте корневые `.env` и `targets.json` по примерам. Задайте
`TELEGRAM_BOT_TOKEN` тестового бота, числовой `SUPERADMIN_TELEGRAM_ID`
владельца тестового стенда и тестовые цели публикаций. Если явный ID
владельца не задан, локальный Compose использует профиль браузерного
gateway с ID `123456789`. Для команд администратора из личного чата
укажите реальный Telegram ID владельца тестового стенда или получите
назначение в панели «Администраторы».

При инициализации тома PostgreSQL создаёт базу `hikari_dev`. Сервис
`migrate` применяет к ней миграции перед запуском backend.

```sh
docker compose -f docker-compose.bot-local.yml up -d --build
docker compose -f docker-compose.bot-local.yml ps
docker compose -f docker-compose.bot-local.yml logs -f bot
```

Miniapp доступен на [localhost:5173](http://localhost:5173).
`BOT_BACKGROUND_WORKERS_ENABLED` в корневом `.env` управляет фоновой
доставкой сообщений в заданные цели.
Compose сам задаёт боту `APP_ENV=development` и
`MINIAPP_URL=http://localhost:5173`. Из Telegram можно скопировать ссылку на
панель или черновик и открыть её в локальном браузере. Для автоматической
публикации тем ИИ задайте настройки по [руководству по ИИ-материалам](ai-materials.md).

В локальном браузере `/events` открывает режим участника под dev-учётной
записью администратора. В Telegram панель требует доступного с устройства
HTTPS-адреса с действующим сертификатом.

## Production

[Инструкция развёртывания](https://github.com/jpegMushrum/hikari-secretary/blob/main/docs/production.md)
описывает подготовку корневого `.env`, `backend/.env`, целей публикаций,
сертификата и импорт из старой SQLite.

```sh
docker compose -f docker-compose.production.yml up -d --build
docker compose -f docker-compose.production.yml logs -f bot
```

Миграции обновляют PostgreSQL. Одноразовый импорт старых данных запускается
отдельно через профиль `legacy-import`. Перед запуском нового бота остановите
предыдущий экземпляр с тем же Telegram-токеном.

## Остановка и обновление

Используйте тот же Compose-файл, которым запускали стенд. Команда `stop bot`
останавливает бота, а `down` останавливает весь стек. Сохраняйте volumes
PostgreSQL и снимка SQLite и каталог медиа на хосте. Перед обновлением сохраните
базу, медиа и конфигурацию. Для пересборки используйте `up -d --build`.
