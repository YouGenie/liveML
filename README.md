# Маршрутизация заявок в университетскую ИТ-поддержку

Путь А. Сотрудник первой линии отправляет короткую русскоязычную заявку и получает результат маршрутизации. Доступны очереди доступа к аккаунту, Wi-Fi, учебного портала и ручного разбора. FastAPI и оценка используют общий адаптер локальной Gemma 4 12B Instruct через LM Studio. Режим тестов использует подменяемый адаптер.

## Окружение и модель

Основной сценарий рассчитан на Linux с Docker Engine, Docker Compose, Git и LM Studio. Python 3.12 и все зависимости проекта устанавливаются в контейнер. Для скриптов проверки подойдет Python 3.11 или новее. Тесты API и перепроверка сохранённой оценки не требуют GPU. Для реального запуска можно воспользоваться CPU при достаточном объёме памяти. Сервис, Airflow и MLflow можно проверять последовательно.

1. Клонировать репозиторий и перейти в его корень.
2. Скачать указанный в `model_profile.json` файл GGUF из [репозитория весов](https://huggingface.co/lmstudio-community/gemma-4-12B-it-GGUF/tree/40b870b). Проверить файл через `sha256sum /путь/к/файлу.gguf` и сравнить с профилем.
3. Открыть LM Studio, загрузить модель с контекстом 2048 и одиночными запросами. Явно выбрать идентификатор из `model_profile.json`. Для Gemma адаптер передаёт `reasoning_effort=none` из профиля модели. Во вкладке Developer запустить сервер на `127.0.0.1:1234`. Проверить ответ на `curl --fail http://127.0.0.1:1234/v1/models`. Для CLI загрузить тем же профилем, например `lms load 'gemma-4-12b' --identifier gemma-4-12b --context-length 2048 --gpu max --parallel 1 --yes`, и запустить `lms server start --bind 127.0.0.1 --port 1234`. Для запуска на CPU использовать `--gpu off` и записать отдельный профиль окружения для нового эксперимента.
4. Выполнить `cp .env.example .env` и `scripts/compose build api airflow`. Скрипт передаёт в Compose текущий Git SHA и тег образа, по умолчанию первые 12 символов SHA. `IMAGE_TAG` и `SOURCE_COMMIT` можно задать при повторной сборке конкретной версии.

Профиль модели заполняют по фактически загруженному файлу и версиям LM Studio и движка, например через `python3 scripts/model_profile.py --help`. Системные параметры и режим мышления сверяют в LM Studio перед реальным сравнением. При первом запуске запрос может быть дольше. При `503` проверить сервер, порт и ID модели. При `504` проверить загрузку и таймаут. При `502` проверить поддержку JSON-схемы и версию движка. При отсутствии прав к Docker нужен доступ к локальному Docker Engine.

## Тесты и оценка

~~~bash
scripts/compose run --rm api python -m pytest -q
scripts/compose up -d mlflow
curl --fail http://127.0.0.1:5000/health
scripts/compose run --rm api python -m pipeline run --run-id baseline-01 --prompt baseline
scripts/compose run --rm api python -m pipeline run --run-id candidate-01 --prompt candidate
~~~

Команда `run` без `--release-id` оценивает и проверяет порог. Код 1 означает блокировку по порогу, код 2 — проблему входных данных или запуска. Новый прогон получает новый `run-id`. В `.runtime/runs/<run-id>/` сохраняются входы, прогнозы и решение проверки. В MLflow на порту 5000 видны прогон, зарегистрированный промпт и трасса. Причины двух ошибок фиксируются в паспорте по ID заявок. Оба промпта проверяются на тех же 20 входах, метрика считается на 18 валидных.

Для повторной проверки сохранённой оценки используют `python -m pipeline gate --report artifacts/release-predictions.json` из Python 3.12 с установленными зависимостями. Для запуска в контейнере смонтируйте папку отчётов.

~~~bash
scripts/compose run --rm -v "$PWD/artifacts:/project/artifacts:ro" api \
  python -m pipeline gate --report artifacts/release-predictions.json
~~~

Проверка пересчитывает метрику по прогнозам и текущему eval, сверяет хеши входов. Зелёный CI подтверждает тесты и данную проверку сохранённого прогона. Его фактический запуск виден во вкладке Actions на GitHub. Любое изменение модельного профиля, промпта, политики, кода сервиса или пайплайна требует нового отчёта.

## Airflow, выпуск и откат

~~~bash
scripts/compose up -d mlflow airflow
scripts/compose logs airflow
scripts/compose exec airflow /opt/airflow/bin/airflow dags list
scripts/compose exec airflow /opt/airflow/bin/airflow dags unpause ticket_router_release
scripts/compose exec airflow /opt/airflow/bin/airflow dags trigger ticket_router_release \
  --run-id demo-baseline --conf '{"prompt":"baseline","release_id":"baseline-v1"}'
scripts/compose exec airflow /opt/airflow/bin/airflow dags trigger ticket_router_release \
  --run-id demo-previous --conf '{"prompt":"rollback_candidate","release_id":"previous-v1"}'
scripts/compose exec airflow /opt/airflow/bin/airflow dags trigger ticket_router_release \
  --run-id demo-candidate --conf '{"prompt":"candidate","release_id":"candidate-v1"}'
scripts/compose exec airflow /opt/airflow/bin/airflow dags trigger ticket_router_release \
  --run-id demo-repeat --conf '{"prompt":"candidate","release_id":"candidate-repeat-v1"}'
scripts/compose exec airflow /opt/airflow/bin/airflow dags list-runs ticket_router_release
~~~

Airflow UI находится на порту 8080. Данные входа для локального standalone хранятся в `.runtime/airflow`. При ручном запуске можно передать те же параметры в UI. Успешный прогон создаёт `.runtime/releases/<release-id>.json`. На baseline из отчёта задача `validate` падает, `publish` получает статус upstream failed, а манифест отсутствует. Отдельный промпт `regression` можно запустить для демонстрации намеренной деградации. Для повтора указать новый `run-id` и новый `release_id`. Повтор не перезаписывает ранее выпущенный файл. Для отката сначала нужны два принятых выпуска.

~~~bash
RELEASE_ID=candidate-v1 scripts/compose up -d --force-recreate api
python3 scripts/smoke.py candidate-v1
RELEASE_ID=previous-v1 scripts/compose up -d --force-recreate api
python3 scripts/smoke.py previous-v1
~~~

Имена в примере нужно взять из успешных запусков. При приёмке сохранить вывод обеих проверок. Если нужно остановить Airflow, сохранив метаданные, выполнить `scripts/compose stop airflow`.

## API и мониторинг

~~~bash
curl --fail http://127.0.0.1:8000/health
curl --fail http://127.0.0.1:8000/version
curl --fail -H 'Content-Type: application/json' \
  -d '{"text":"В библиотеке пропадает Wi-Fi."}' http://127.0.0.1:8000/predict
scripts/compose logs --no-log-prefix api | python3 scripts/summarize_logs.py
~~~

Успешный ответ содержит категорию из `account_access`, `wifi`, `learning_portal`, `manual_review`, ID выпуска и ID запроса. Вход — от 1 до 500 символов после обрезки пробелов. Ошибки содержат безопасное сообщение и ID запроса. Для наблюдения сохраняются статус, версия, задержка, длина входа и число токенов, когда модель их сообщает. Сырой текст заявок, исключения провайдера и секреты в рабочие логи не пишутся. Трасса с текстом создаётся специально при eval на учебной заявке.

Локальные вызовы не имеют платы за API. Бюджет составляет один вызов на валидный запрос, 18 вызовов на эталонный прогон. После обновления прогнать те же контрольные заявки. Если точность упала ниже 16 из 18 либо провалилась обязательная проверка, сверить версию, логи и повторить прогон. При подтверждении откатить выпуск. Новые пограничные случаи можно разметить вместе с сотрудником первой линии и добавить в новую версию учебного набора после удаления персональных данных.

Ход выполнения и фактические доказательства перечислены в [паспорте проекта](project_passport.md).
