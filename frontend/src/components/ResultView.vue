<script setup lang="ts">
import { computed } from "vue";

import type { ScrapeResult } from "../types";

const props = defineProps<{ result: ScrapeResult }>();

const quotes = computed(() => props.result.quotes ?? []);
const links = computed(() => props.result.links ?? []);
const headings = computed(() => props.result.headings ?? []);
</script>

<template>
  <div class="card result">
    <h2 class="result__title">{{ result.title || "(без заголовка)" }}</h2>
    <p class="result__meta">
      <a :href="result.url" target="_blank" rel="noreferrer">{{ result.url }}</a>
      <span v-if="typeof result.status_code === 'number'" class="chip">HTTP {{ result.status_code }}</span>
      <span v-if="result.engine" class="chip">движок: {{ result.engine }}</span>
      <span v-if="typeof result.text_length === 'number'" class="chip">
        {{ result.text_length }} символов текста
      </span>
    </p>

    <p v-if="result.description" class="result__description">{{ result.description }}</p>

    <section v-if="quotes.length > 0" class="result__section">
      <h3>Цитаты ({{ quotes.length }})</h3>
      <ul class="quotes">
        <li v-for="(quote, index) in quotes" :key="index" class="quote">
          <p class="quote__text">{{ quote.text }}</p>
          <p class="quote__author">— {{ quote.author ?? "неизвестно" }}</p>
          <p v-if="quote.tags.length > 0" class="quote__tags">
            <span v-for="tag in quote.tags" :key="tag" class="chip chip--tag">{{ tag }}</span>
          </p>
        </li>
      </ul>
    </section>

    <section v-if="headings.length > 0" class="result__section">
      <h3>Заголовки ({{ headings.length }})</h3>
      <ul class="list">
        <li v-for="(heading, index) in headings" :key="index">{{ heading }}</li>
      </ul>
    </section>

    <section v-if="links.length > 0" class="result__section">
      <h3>Ссылки ({{ result.links_count ?? links.length }})</h3>
      <ul class="list">
        <li v-for="(link, index) in links.slice(0, 30)" :key="index">
          <a :href="link.href" target="_blank" rel="noreferrer">{{ link.text || link.href }}</a>
        </li>
      </ul>
    </section>

    <section v-if="result.text_excerpt" class="result__section">
      <h3>Фрагмент текста</h3>
      <p class="result__excerpt">{{ result.text_excerpt }}</p>
    </section>

    <details class="result__raw">
      <summary>Показать JSON-ответ</summary>
      <pre>{{ JSON.stringify(result, null, 2) }}</pre>
    </details>
  </div>
</template>
