# Запуск сервера атласа

Карта открывается по прежней ссылке GitHub Pages. Для входа и загрузки нужен общедоступный HTTPS-сервер. Он проверяет подпись Telegram, хранит SQLite и медиа, обрабатывает очередь и раз в час собирает модель в Forma. Для обычного участника достаточно Telegram. [Открыть карту](https://betalayer.github.io/rnimu-atlas-demo/)

## На GitHub для пробного запуска

1. Войдите в GitHub как владелец, откройте форму создания Codespace и выберите ветку `main`. Проверьте конфигурацию **Публичный атлас · Telegram** (`.devcontainer/public/devcontainer.json`) и нажмите **Create codespace**. Если открылся старый закрытый пилот, создайте отдельный Codespace с публичной конфигурацией. [Создать Codespace](https://github.com/codespaces/new?repo=1489053176&ref=main&devcontainer_path=.devcontainer%2Fpublic%2Fdevcontainer.json)
2. Если в прежнем сервисе уже есть заявки, сначала выполните [перенос данных](#перенос-данных-из-прежнего-сервиса). Затем откройте в редакторе **Ports → 3000 → Port Visibility → Public**. Скопируйте **Forwarded Address**. Видимость Public позволяет студентам открывать API без учётной записи GitHub. Если организация запрещает публичные порты, для этого варианта потребуется разрешение администратора.
3. В терминале Codespace выполните `python3 scripts/activate_backend.py --check-only`. Затем добавьте адреса в BotFather по инструкции ниже и выполните `python3 scripts/activate_backend.py`. Скрипт проверит публичный порт и отправит конфигурацию GitHub Pages в `gh-pages`. Для этого у вашей учётной записи должен быть доступ на запись. Если сервер ещё запускается, `bash scripts/start-pilot.sh` дождётся готовности и напечатает адрес API.

В одном Codespace адрес сохраняется между остановками. GitHub останавливает простаивающий Codespace, в это время загрузка и вход недоступны. Запустите тот же Codespace, чтобы продолжить. Фото, база и ключи лежат в `.public-atlas-data` рабочей копии. Удаление Codespace удаляет локальное хранилище. Скачайте резервную копию на личный носитель до удаления. Старый закрытый пилот имеет отдельную базу в `.pilot-data`. Непрерывная работа Codespaces расходует квоту владельца. [О жизненном цикле Codespaces](https://docs.github.com/en/codespaces/about-codespaces/understanding-the-codespace-lifecycle)

## Постоянный сервер со своим доменом

Потребуются сервер Linux x86-64 с Docker Compose, доменное имя с DNS-записью на этот сервер и доступные извне TCP-порты 80 и 443. В клоне `BetaLayer/rnimu-atlas-demo` выполните команды ниже, заменив `atlas.example.org` своим доменом. При наличии `.env` добавьте или измените в нём строку `ATLAS_HOST`.

```sh
# Для новой установки с пустым .env
printf '%s\n' 'ATLAS_HOST=atlas.example.org' >> .env
docker compose up -d --build
docker compose ps
python3 scripts/activate_backend.py --check-only https://atlas.example.org
```

Caddy получит TLS-сертификат и перенаправит HTTPS-запросы на FastAPI. Внешний доступ нужен к Telegram для входа в браузере и к центру сертификации для выпуска и продления сертификата. Каталог `/data` находится в именованном томе `atlas_data`. Он переживает перезапуск и пересоздание контейнера. Команда `docker compose down -v` удаляет том вместе с базой и файлами. Размер хранилища и резервные копии контролирует владелец. Для обновления используйте тот же каталог проекта и `docker compose up -d --build`.

Если у рабочей группы уже есть заявки, выполните перенос данных из следующего раздела. После настройки BotFather выполните `python3 scripts/activate_backend.py https://atlas.example.org` из своей рабочей копии с правом записи в `gh-pages`.

## Перенос данных из прежнего сервиса

До переключения Pages приостановите приём на прежнем сервере и получите у владельца финальный приватный ZIP входных данных и его SHA-256. Сверьте число заявок и профилей на прежнем сервере с выводом импорта. Если приём на прежнем сервере продолжался, получите новый снимок с учётом поздних загрузок. Если новый API уже принял собственные заявки, сохраните обе базы и сверяйте их отдельно. Ниже процедура для нового сервера, на котором участники ещё ничего не отправляли.

В терминале Linux (Codespace или ваш сервер) храните присланный ZIP в приватном каталоге. Укажите его путь и полученную отдельно контрольную сумму. Все команды этого раздела выполняются в одной оболочке из каталога репозитория.

```bash
umask 077
mkdir -p -m 700 .atlas-backups
read -r -p 'Путь к приватному ZIP: ' archive
read -r -p 'SHA-256 от владельца: ' digest
restored=$(mktemp -d .atlas-backups/transfer-XXXXXXXX)
python3 scripts/restore_legacy_atlas.py --archive "$archive" --sha256 "$digest" --data "$restored/data"
```

Продолжайте после успешной проверки числа заявок. Импорт проверяет контрольную сумму каждого оригинала, целостность SQLite и создаёт новый ключ входа. Прежняя привязка Telegram отсутствует в таком экспорте. История авторства сохраняется за архивными профилями. Для привязки старой истории потребуется отдельная проверка владельца профиля.

**В публичном Codespace.** Новый сервер уже создал свою рабочую базу. Пока порт 3000 закрыт для публики, остановите процесс, переместите эту базу в приватную копию и установите прошедший проверку каталог. `-T` задаёт точное имя каталога. После сна Codespace запустит приложение с этим же хранилищем.

```bash
set -e
test "${RNIMU_PUBLIC_ENROLLMENT:-}" = 1
test -f "$restored/data/crowd.sqlite3"
bash scripts/start-pilot.sh --stop
mv -T .public-atlas-data "$restored/before-import"
mv -T "$restored/data" .public-atlas-data
bash scripts/start-pilot.sh
```

**В Docker.** Остановите API, оставив его исходный том на месте. В `.env` задайте `ATLAS_DATA_VOLUME` с новым уникальным именем (пример `rnimu-atlas-import-20261210`). Это имя сохранится при следующих запусках `docker compose`. Выполните команды ниже после изменения `.env`. Проверка пустоты защищает выбранный том от записи поверх существующей базы.

```bash
docker compose stop api
```

```bash
set -e -o pipefail
test -f "$restored/data/crowd.sqlite3"
tar -C "$restored/data" -cf - . | docker compose run --rm --no-deps -T --entrypoint sh api -eu -c 'test -z "$(ls -A /data)"; tar -C /data --no-same-owner -xf -; test -s /data/crowd.sqlite3'
docker compose up -d api
```

На новом сервере проверьте `python3 scripts/activate_backend.py --check-only` (на VPS передайте адрес API). В Codespaces перед этой проверкой откройте порт. Когда подтверждены состав архива, работа входа и сохранение пробного снимка, выполните подключение GitHub Pages из инструкции запуска. Сохраните приватный ZIP и исходную базу до окончания проверки миграции.

## Настройка Архо

В **@BotFather → @pirogovcraft_support_bot → Bot Settings → Web Login** (в некоторых клиентах — **Login Widget**) укажите два значения для входа в обычном браузере. В примере `https://atlas.example.org` обозначает полный адрес API из шага установки. Для Codespaces используйте его реальный адрес `https://ИМЯ-3000.app.github.dev`.

| Поле BotFather | Значение |
| --- | --- |
| Trusted Origins → Add a Trusted Origin | `https://atlas.example.org` |
| Redirect URIs → Add a Redirect URI | `https://atlas.example.org/auth/telegram/continue` |

У кнопки меню Mini App оставьте `https://betalayer.github.io/rnimu-atlas-demo/`. Клиент открывается на Pages и отправляет подтверждённую Telegram сессию на выбранный API. Для запуска используется публичный Client ID Архо `9124928572`. Для проверки откройте карту через кнопку Архо, отправьте тестовое фото с согласия участника и убедитесь, что после повторного открытия оно видно в **Профиле**. В обычном браузере проверьте отдельный вход через Telegram.

## Резервная копия

Надёжная копия включает весь каталог данных, в том числе базу, ключи и медиа, в момент, когда приложение остановлено. Для Docker выполните в каталоге проекта следующие команды. Временный контейнер читает том и передаёт архив владельцу. Старые копии остаются в `.atlas-backups`.

```sh
mkdir -p -m 700 .atlas-backups
umask 077
docker compose stop api
docker compose run --rm --no-deps -T --entrypoint tar api -C /data -czf - . > ".atlas-backups/atlas-$(date -u +%Y%m%dT%H%M%SZ).tar.gz"
docker compose up -d api
```

Скопируйте архив в приватное хранилище за пределами сервера. Для Codespaces используйте `.public-atlas-data` как каталог данных и храните резервную копию за пределами Codespace. В публичный репозиторий входят только код, общедоступные исходники модели и интерфейс.
