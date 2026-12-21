---
id: COMPAT-IDEA-02
type: idea
module: compat
status: audit
priority: P1
tags:
  - frostpunk
  - design/compat
---

# Топливо и авиационная прогрессия

> [!info] Статус
> Требуется исследование; состояние модов и совместимость не подтверждены.

Источник: Переписка и исходный список модов. Приоритет предложен для планирования.

## Концепция

Create Propulsion: Simulated + Chemica Fuels Compatibility, Create Aeronautics: burner fuels, Create Liquid Fuel, TFMG, Aviate (Discord), Diesel Generators только как зависимость Aviate по исходной идее, AeroEngine / Avionics. Проверить реальные топливные теги и единицы, доступность API; сравнить входы и выходы, исключить одновременно два несовместимых топлива/вечные циклы. Переписать рецепты Propulsion только по утверждённой прогрессии; не удалять обязательный ресурс Aviate, пока не проверена цепочка.

## Связи

- [[CORE-IDEA-01 - Аудит сборки|CORE-IDEA-01]]
- [[IND-IDEA-03 - Крафты и KubeJS|IND-IDEA-03]]

## Атомарные задачи для Codex

- COMPAT-03: проверить один вид Chemica fuel в Propulsion.
- Отдельно burner fuels, Aviate/Diesel Generators dependency audit.
- Удаление рецептов — IND-IDEA-03.

## Критерии проверки / результат MVP

- Топливо принимается только корректным механизмом, расход фактический; не нарушены зависимости и достижимость рецептов.

## Открытые решения

- Какая авиация остаётся? Какие виды топлива, рецепты и моды подлежат вырезанию?

[[START|К оглавлению]]
