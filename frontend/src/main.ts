import { createApp } from "vue";

import App from "./App.vue";
import { initSentry } from "./sentry";
import "./styles.css";

const app = createApp(App);
// Лабораторная 5: ошибки и трейсы frontend уходят в GlitchTip.
initSentry(app);
app.mount("#root");
