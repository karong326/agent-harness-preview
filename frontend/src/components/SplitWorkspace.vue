<script setup>
import {computed, onBeforeUnmount, onMounted, ref} from 'vue';
import {clampSplit, splitAtPointer} from '../workspace_split.js';
const props=defineProps({inspectorOpen:{type:Boolean,default:true}});

const content = ref(null);
const ratio = ref(0.5);
const dragging = ref(false);
let observer;
const columns = computed(() => props.inspectorOpen ? `${ratio.value}fr 8px ${1 - ratio.value}fr` : 'minmax(0,1fr)');
const reset = () => { ratio.value = 0.5; };
function move(event) {
  if (!dragging.value) return;
  const bounds = content.value.getBoundingClientRect();
  ratio.value = splitAtPointer(event.clientX, bounds.left, bounds.width - 8);
}
function start(event) {
  if (event.button !== 0) return;
  event.preventDefault();
  dragging.value = true;
  event.currentTarget.setPointerCapture?.(event.pointerId);
}
function key(event) {
  if (!['ArrowLeft','ArrowRight','Home'].includes(event.key)) return;
  event.preventDefault();
  if (event.key === 'Home') reset();
  else ratio.value = clampSplit(ratio.value + (event.key === 'ArrowLeft' ? -0.05 : 0.05), content.value.clientWidth - 8);
}
onMounted(() => {
  if (typeof ResizeObserver === 'undefined') return;
  observer = new ResizeObserver(() => {
    ratio.value = clampSplit(ratio.value, content.value.clientWidth - 8);
  });
  observer.observe(content.value);
});
onBeforeUnmount(() => observer?.disconnect());
defineExpose({reset});
</script>

<template>
  <main class="workspace-shell">
    <slot name="sidebar" />
    <div ref="content" class="workspace-content" :class="{'is-resizing':dragging}" :style="{gridTemplateColumns:columns}">
      <slot />
      <div v-show="inspectorOpen" class="workspace-divider" role="separator" tabindex="0" aria-label="调整对话与任务面板宽度" aria-orientation="vertical"
        :aria-valuenow="Math.round(ratio * 100)" aria-valuemin="0" aria-valuemax="100"
        title="拖动调整宽度，双击或 Home 恢复等宽" @pointerdown="start" @pointermove="move"
        @pointerup="dragging = false" @pointercancel="dragging = false" @lostpointercapture="dragging = false" @dblclick="reset" @keydown="key" />
      <div v-show="inspectorOpen" class="workspace-inspector"><slot name="inspector" /></div>
    </div>
  </main>
</template>
