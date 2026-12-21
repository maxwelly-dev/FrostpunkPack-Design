---
id: COMPAT-IDEA-03
type: idea
module: compat
status: requested
priority: P0
tags:
  - frostpunk
  - design/compat
---

# Жидкости Corium и вода

> [!info] Статус
> Запрошено пользователем; детали реализации ещё не утверждены.

Источник: Переписка и исходный список модов. Приоритет предложен для планирования.

## Концепция

Flowing Fluids: исключить Corium из симуляции. Physics Mod Pro: выключить всё кроме воды. Проверить Streams Reflowing, PmWeather Flowing Fluids Compat, Create fluid transport, Wakes Reforged. Не менять глобальную гидрологию без проверки; искать конфиг/теги исключений, Java patch только если необходимо. Проверить Sable водную физику отдельно. Не угадывать точный fluid registry ID Corium: найти его в установленном экземпляре.

## Связи

- [[CORE-IDEA-01 - Аудит сборки|CORE-IDEA-01]]
- [[WG-IDEA-04 - Реки Streams Reflowing|WG-IDEA-04]]

## Атомарные задачи для Codex

- COMPAT-04: выяснить registry ID и сделать минимальный blacklist.
- Отдельно Physics Mod Pro profile.
- COMPAT-08: тест жидкости Create хранения/выдачи/transport.

## Критерии проверки / результат MVP

- Corium исключён именно из нужной симуляции; обычные жидкости и речное течение сохранились. Physics Mod Pro не конкурирует с Sable вне воды.

## Открытые решения

- Реальный источник Corium, доступная настройка Physics Mod Pro, клиент/сервер.

[[START|К оглавлению]]
