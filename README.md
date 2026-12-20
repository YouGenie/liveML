# Маршрутизация заявок в университетскую ИТ-поддержку

Я выбрал путь А - локальную LLM. Сервис помогает сотруднику первой линии ИТ-поддержки университета распределять короткие русскоязычные заявки по четырём категориям.

- `account_access` - проблемы с аккаунтом, паролем или входом;
- `wifi` - проблемы с Wi-Fi;
- `learning_portal` - проблемы с учебным порталом;
- `manual_review` - остальные или неоднозначные заявки для ручного разбора.

## Как устроен проект

FastAPI передаёт заявку с промптом в Gemma через LM Studio. Адаптер общий для сервиса и оценки, в тестах работает заглушка. Airflow выпускает версию после успешной проверки, MLflow хранит эксперименты и промпты. Сервис работает в Docker.

## Окружение и модель

Нужны Linux (я запускал на Ubuntu), Docker Engine, Docker Compose, Git и LM Studio. Python 3.12 и зависимости устанавливаются в контейнере. Вспомогательным скриптам достаточно Python 3.11.

Эксперименты я проводил на NVIDIA GeForce RTX 5060 Ti 16 ГБ. Модель занимала дополнительно около 7,6 ГиБ VRAM. При достаточном объёме RAM можно использовать CPU. Сервис, Airflow и MLflow можно запускать по очереди.

1. Клонировать репозиторий и перейти в его корень.

   ~~~bash
   git clone https://github.com/YouGenie/liveML.git
   cd liveML
   ~~~

2. Скачать указанный в `model_profile.json` файл GGUF из [репозитория весов](https://huggingface.co/lmstudio-community/gemma-4-12B-it-GGUF/tree/40b870b). Сравнить результат `sha256sum /путь/к/файлу.gguf` с профилем.
3. В LM Studio загрузить модель с контекстом 2048, одним запросом за раз и ID из `model_profile.json`. Адаптер передаёт `reasoning_effort=none` из профиля. Во вкладке Developer запустить сервер на `127.0.0.1:1234` или выполнить команды CLI.

   ~~~bash
   lms load 'gemma-4-12b' --identifier gemma-4-12b --context-length 2048 --gpu max --parallel 1 --yes
   lms server start --bind 127.0.0.1 --port 1234
   ~~~

   Проверить сервер командой `curl --fail http://127.0.0.1:1234/v1/models`. Для CPU использовать `--gpu off` и сохранить отдельный профиль окружения.
4. Подготовить окружение и собрать образы.

   ~~~bash
   cp .env.example .env
   scripts/compose build api airflow
   ~~~

   Скрипт передаёт в Compose текущий Git SHA и тег образа (первые 12 символов SHA). Для повторной сборки конкретной версии можно задать `IMAGE_TAG` и `SOURCE_COMMIT`.

Профиль заполняется по файлу модели и версиям LM Studio и движка (`python3 scripts/model_profile.py --help`). Перед оценкой сверить настройки, включая thinking. Первый запрос может быть дольше обычного.

### Что проверить при ошибках

- `503` - сервер LM Studio, порт и ID модели.
- `504` - загрузку модели и таймаут.
- `502` - версию движка и поддержку JSON-схемы.
- При ошибке прав доступа - доступ к локальному Docker Engine.

## Тесты и оценка качества

Я составил 20 учебных заявок (18 для подсчёта accuracy, две для проверки некорректного ввода). Обе версии проверил на одних заявках.

- Baseline - 15/18 (83,3%), выпуск заблокирован.
- Candidate - 18/18 (100%), все обязательные проверки прошли.

Запуск тестов и повторное сравнение.

~~~bash
scripts/compose run --rm api python -m pytest -q
scripts/compose up -d mlflow
curl --fail http://127.0.0.1:5000/health
scripts/compose run --rm api python -m pipeline run --run-id baseline-01 --prompt baseline
scripts/compose run --rm api python -m pipeline run --run-id candidate-01 --prompt candidate
~~~

После запуска MLflow дождаться ответа `/health`. Команда `run` без `--release-id` оценивает промпт и проверяет порог. Код 1 означает блокировку (для baseline она ожидаема), код 2 - сбой данных или запуска. Для каждого прогона нужен новый `run-id`. Отчёты в `.runtime/runs/<run-id>/`, эксперименты, Registry и трассы - в MLflow на порту 5000.

Без модели в Python 3.12 с зависимостями выполнить `python -m pipeline gate --report artifacts/release-predictions.json` или ту же команду в Docker.

~~~bash
scripts/compose run --rm -v "$PWD/artifacts:/project/artifacts:ro" api \
  python -m pipeline gate --report artifacts/release-predictions.json
~~~

Quality gate пересчитывает точность и сверяет хеши входов. GitHub Actions запускает тесты и gate при push и pull request без модели, ключей и GPU. Результаты во вкладке Actions. При изменении кода, профиля, промпта или критериев повторить оценку и сохранить отчёт.

## Airflow, выпуск и откат

DAG `ticket_router_release` запускается вручную и проходит шаги `prepare`, `evaluate`, `validate`, `publish`.

~~~bash
scripts/compose up -d mlflow airflow
scripts/compose logs airflow
~~~

Дождаться запуска Airflow. Интерфейс на порту 8080, данные для входа в `.runtime/airflow`. Через него можно передать те же параметры.

~~~bash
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

Успешный прогон создаёт `.runtime/releases/<release-id>.json`. На baseline `validate` завершился ошибкой, `publish` получил `upstream_failed`, файла версии нет. Для демонстрации ухудшения можно передать промпт `regression`. При повторе указать новые `run-id` и `release_id`, чтобы предыдущий выпуск остался доступен.

После успешных запусков `demo-previous` и `demo-candidate` проверить обе версии и вернуть текущую. Перед каждым smoke-тестом дождаться запуска API.

~~~bash
RELEASE_ID=candidate-v1 scripts/compose up -d --force-recreate api
python3 scripts/smoke.py candidate-v1
RELEASE_ID=previous-v1 scripts/compose up -d --force-recreate api
python3 scripts/smoke.py previous-v1
RELEASE_ID=candidate-v1 scripts/compose up -d --force-recreate api
python3 scripts/smoke.py candidate-v1
~~~

Подставить ID успешных выпусков и сохранить результаты. `scripts/compose stop airflow` останавливает Airflow с сохранением метаданных.

## API и мониторинг

~~~bash
curl --fail http://127.0.0.1:8000/health
curl --fail http://127.0.0.1:8000/version
curl --fail -H 'Content-Type: application/json' \
  -d '{"text":"В библиотеке пропадает Wi-Fi."}' http://127.0.0.1:8000/predict
scripts/compose logs --no-log-prefix api | python3 scripts/summarize_logs.py
~~~

Пример сохранённого ответа на заявку о Wi-Fi.

~~~json
{
  "category": "wifi",
  "version": "candidate-v1",
  "request_id": "449105c2-3236-4585-bd40-a6ae37bfa5f5"
}
~~~

В ответе категория, версия и уникальный `request_id`. Длина заявки - 1–500 символов после обрезки пробелов. Пустой запрос возвращает 422 без вызова модели, ошибки содержат сообщение и ID запроса.

В логах есть ID запроса, статус, версия, задержка, длина текста и токены (если доступны). Тексты заявок, исключения модели и секреты в рабочие логи не попадают. Трасса с текстом создаётся при оценке учебной заявки.

За подписку и API платить не нужно. На корректную заявку - один вызов модели, на eval - 18. После обновления повторить оценку на том же наборе. При результате ниже 16/18 или провале обязательной проверки сверить версию и логи, повторить оценку и при подтверждении проблемы откатить выпуск. Новые случаи разметить с сотрудником поддержки и добавить в набор после удаления персональных данных.

## Ограничения

Заявки с несколькими проблемами отправляются на ручной разбор. Результат в 100% получен на маленьком учебном наборе. Качество на реальных заявках ещё нужно проверить. Скорость зависит от компьютера.

Подробные результаты и ссылки на отчёты есть в [паспорте проекта](project_passport.md).
