---
id: COMPAT-IDEA-04
type: idea
module: compat
status: audit
priority: P0
tags:
  - frostpunk
  - design/compat
---

# Погода и аэродинамика

> [!info] Статус
> Требуется исследование; состояние модов и совместимость не подтверждены.

Источник: Переписка и исходный список модов. Приоритет предложен для планирования.

## Концепция

ProtoManly's Weather, PMweather Aeronautics compat, PMWeatherCM1, Cool Rain Reforged, Sable Cool Rain, Create Rain Fix, Serene Seasons / Plus и Falling Snow; PMWeather Flowing Fluids Compat. AeroWeather только если имеющаяся аэродинамика не работает; Breeze Maker удалить, если AeroWeather всё же нужен. Проверять отдельно ветер, дождь, снег, грозу и аэродинамику Sable/Aeronautics. Не применять один порыв ветра двумя модами.

## Связи

- [[CORE-IDEA-01 - Аудит сборки|CORE-IDEA-01]]

## Атомарные задачи для Codex

- COMPAT-05a: тест аэродинамики без AeroWeather.
- COMPAT-05b: решение о необходимости AeroWeather; отдельно Breeze Maker.
- Отдельные тесты дождя/снега/ветра.

## Критерии проверки / результат MVP

- Ветер влияет предсказуемо, дождь/снег не дублируются; контрольная физическая конструкция корректна на клиенте и сервере.

## Открытые решения

- Физика ветра и штормов должна быть декоративной или опасной для построек?

[[START|К оглавлению]]
