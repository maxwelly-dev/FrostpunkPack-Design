---
id: WG-IDEA-01
type: idea
module: world
status: proposal
priority: P0
tags:
  - frostpunk
  - design/world
---

# Контракты среды мира

> [!info] Статус
> Предложение для обсуждения, не утверждённое ТЗ.

Источник: Предыдущий Worldgen.md, переписка и последние уточнения пользователя. Приоритет предложен для планирования.

## Концепция

```mermaid
flowchart TD
 A[Climate and geography] --> B[Terrain and geology]
 B --> C[Hydrology / Streams Reflowing]
 A --> D[Mixed soil profiles]
 B --> D
 C --> D
 D --> E[Vegetation and forests]
 A --> E
 C --> E
 E --> F[Ecology and wildlife]
 F --> G[Surface details and structures]
 B --> H[Dynamic disturbances / Sable]
 A --> H
```

Это концептуальные зависимости, не буквальный порядок стадий Minecraft Worldgen API. Гидрология и рельеф могут потребовать совместного расчёта.

Общие параметры окружения:

```yaml
environment:
  temperature:
  precipitation:
  humidity:
  elevation:
  slope:
  soil_type:
  soil_composition:
  soil_depth:
  soil_fertility:
  rock_type:
  water_distance:
  groundwater:
  sunlight:
  wind_exposure:
  snow_coverage:
  vegetation_density:
```

Это модель данных, не готовый конфиг. По возможности вычислять параметры детерминированно из seed и существующих полей, кэшировать на подходящем масштабе. Проверять швы чанков, порядок генерации и производительность.

Три уровня: **Static Worldgen** (рельеф, геология, вода, почва); **Environmental Decoration** (деревья, растения, камни, мох); **Dynamic Environment** (снег, замерзание, эрозия, физические события, животные, климат).

## Связи

- [[CORE-IDEA-01 - Аудит сборки|CORE-IDEA-01]]
- [[CORE-IDEA-02 - Основа проекта и API|CORE-IDEA-02]]
- [[TH-IDEA-01 - Климат и Cold Sweat|TH-IDEA-01]]

## Атомарные задачи для Codex

- WG-CORE: аудит Still Life, Still Life Restoned, Biome Replacer и других генераторов; отдельно проверить 2032 World Height.
- WG-CORE-02: минимальный контракт чтения статических данных (seed, координаты, климат, рельеф) с определёнными единицами и владельцем.
- WG-CORE-03: тест генерации контрольных seed, швов чанков и порядка загрузки.

## Критерии проверки / результат MVP

- Одни и те же seed и настройки дают повторяемые поля; генерация не зависит от порядка загрузки чанков.
- Потребители не порождают конкурирующую гидрологию и климат.

## Открытые решения

- Чей генератор является основным? Какой предел высоты и производительности реалистичен? Не менять существующие миры без плана миграции.

[[START|К оглавлению]]
