---
id: IND-IDEA-03
type: idea
module: industry
status: requested
priority: P1
tags:
  - frostpunk
  - design/industry
---

# Крафты и KubeJS

> [!info] Статус
> Запрошено пользователем; детали реализации ещё не утверждены.

Источник: Переписка и исходный список модов. Приоритет предложен для планирования.

## Концепция

Утверждённые направления переработки: scaffolding; belts из resin; множество рецептов backpacks; Create mechanisms; Oxide recycling через Create; полный rewrite рецептов Create Propulsion: Simulated, убрать cobble→lava; убрать лишние рецепты Diesel Generators, если мод нужен только Aviate. Уточнить Geo-Resonance после анализа, а не вслепую. Разделить KubeJS scripts по доменам. Сначала получить точные recipe ID, входы, выходы, зависимости и конфликтующие альтернативы. Отключение рецепта не обязательно отключает loot/trades/JEI/EMI; проверять пути получения.

## Связи

- [[CORE-IDEA-01 - Аудит сборки|CORE-IDEA-01]]
- [[CORE-IDEA-02 - Основа проекта и API|CORE-IDEA-02]]

## Атомарные задачи для Codex

- IND-04a: scaffolding; IND-04b: belts; IND-04c: Create mechanisms.
- IND-04d: Oxide recycling; IND-04e: backpacks.
- IND-05: удалить подтверждённый cobble→lava обход; затем по одной цепочке Propulsion.
- IND-07: ревизия Diesel Generators и Geo-Resonance отдельно.

## Критерии проверки / результат MVP

- Вывод изменённых recipe ID, тест каждого рецепта и отсутствие случайного удаления соседних.
- Технологическая цепочка достижима, нет необоснованных циклов ресурсов.

## Открытые решения

- Resin: существующий ингредиент или собственный? Выходы и новые финальные рецепты ещё не определены.

[[START|К оглавлению]]
