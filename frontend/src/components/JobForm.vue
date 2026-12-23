<script setup lang="ts">
import { computed, ref } from "vue";

const props = defineProps<{ modelValue: string; busy: boolean; buttonLabel?: string }>();

const emit = defineEmits<{
  "update:modelValue": [value: string];
  submit: [url: string];
}>();

const touched = ref(false);

function isValid(value: string): boolean {
  const trimmed = value.trim();
  return trimmed.startsWith("http://") || trimmed.startsWith("https://");
}

const invalid = computed(() => touched.value && !isValid(props.modelValue));

function onInput(event: Event) {
  emit("update:modelValue", (event.target as HTMLInputElement).value);
}

function onSubmit(event: Event) {
  event.preventDefault();
  touched.value = true;
  if (isValid(props.modelValue)) {
    emit("submit", props.modelValue.trim());
  }
}
</script>

<template>
  <form class="card form" @submit="onSubmit">
    <label class="form__label" for="url">URL для скрапинга</label>
    <div class="form__row">
      <input
        id="url"
        class="form__input"
        type="text"
        inputmode="url"
        placeholder="https://quotes.toscrape.com/scroll"
        :value="modelValue"
        autocomplete="off"
        spellcheck="false"
        @input="onInput"
      />
      <button class="button" type="submit" :disabled="busy">
        {{ busy ? "Выполняется…" : (buttonLabel ?? "Запустить") }}
      </button>
    </div>
    <p v-if="invalid" class="form__hint form__hint--error">
      URL должен начинаться с http:// или https://
    </p>
  </form>
</template>
