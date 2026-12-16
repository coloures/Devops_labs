<script setup lang="ts">
import { computed } from "vue";

import { STATUS_LABELS, type JobStatus } from "../types";

const props = defineProps<{ status: JobStatus }>();

const label = computed(() => STATUS_LABELS[props.status]);
</script>

<template>
  <span class="badge" :class="`badge--${status}`">{{ label }}</span>
</template>
