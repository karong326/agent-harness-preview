<script setup>
import {onMounted, onUnmounted} from 'vue';
import {useRouter} from 'vue-router';

const router = useRouter();
const onIdentityReset = () => router.replace('/login');
onMounted(() => window.addEventListener('harness:identity-reset', onIdentityReset));
onUnmounted(() => window.removeEventListener('harness:identity-reset', onIdentityReset));
</script>

<template>
  <router-view />
</template>
