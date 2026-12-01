<script setup>
import {nextTick, onBeforeUnmount, onMounted, reactive, ref} from 'vue';
import {useRouter} from 'vue-router';
import {authState} from '../auth_state.js';
import {captchaImage, identityHome} from '../auth.js';
import {LoginVerification} from '../login_flow.js';

const router = useRouter();
const email = ref('');
const emailCode = ref('');
const accessCode = ref('');
const emailInput = ref(null);
const emailCodeInput = ref(null);
const accessInput = ref(null);
const captchaInput = ref(null);
const captchaAnswer = ref('');
const captchaOpen = ref(false);
const verification = reactive(new LoginVerification(authState));
const accessReady = ref(false);
const accessHumanToken = ref('');
const configLoading = ref(true);
const notice = ref('');
const cooldown = ref(0);
let cooldownTimer;
let captchaTrigger;

onMounted(async () => {
  authState.error = '';
  try { await authState.loadConfig(); }
  catch (error) {
    authState.accessEnabled = false;
    authState.emailEnabled = false;
    authState.error = error.message;
  }
  finally { configLoading.value = false; }
});
onBeforeUnmount(() => clearInterval(cooldownTimer));

function startCooldown() {
  clearInterval(cooldownTimer);
  cooldown.value = 60;
  cooldownTimer = setInterval(() => {
    cooldown.value -= 1;
    if (cooldown.value <= 0) clearInterval(cooldownTimer);
  }, 1000);
}

async function openCaptcha(action) {
  if (action === 'email' && !emailInput.value?.reportValidity()) return;
  if (!verification.selectAction(action)) return;
  if (!captchaOpen.value) captchaTrigger = document.activeElement;
  captchaOpen.value = true;
  captchaAnswer.value = '';
  authState.error = '';
  await nextTick();
  captchaInput.value?.focus();
  try { await authState.refreshChallenge(); }
  catch (error) { authState.error = error.message; }
}

function closeCaptcha() {
  if (!verification.canClose()) return;
  captchaOpen.value = false;
  captchaAnswer.value = '';
  nextTick(() => captchaTrigger?.focus());
}

async function verifyCaptcha() {
  if (verification.busy || authState.busy) return;
  authState.error = '';
  notice.value = '';
  try {
    const result = await verification.verify(captchaAnswer.value, email.value.trim());
    if (result.type === 'email') {
      notice.value = '验证码已发送，请查收邮箱';
      startCooldown();
      closeCaptcha();
      await nextTick();
      emailCodeInput.value?.focus();
    } else {
      accessHumanToken.value = result.humanToken;
      accessReady.value = true;
      closeCaptcha();
      await nextTick();
      accessInput.value?.focus();
    }
  } catch (error) {
    authState.error = error.message;
    captchaAnswer.value = '';
    await authState.refreshChallenge().catch(() => {});
  }
}

async function emailLogin() {
  try {
    await authState.loginEmail(email.value.trim(), emailCode.value.trim());
    await router.replace(identityHome(authState.identity));
  } catch { /* AuthState displays the server message. */ }
}

async function accessLogin() {
  try {
    await authState.loginAccessVerified(accessCode.value, accessHumanToken.value);
    accessHumanToken.value = '';
    await router.replace(identityHome(authState.identity));
  } catch {
    accessHumanToken.value = '';
    accessReady.value = false;
  }
}
</script>

<template>
  <main class="login-page">
    <section class="login-card" aria-labelledby="login-heading" :inert="captchaOpen">
      <div class="login-brand-mark" aria-hidden="true">H</div>
      <h1 id="login-heading">Agent Harness</h1>
      <p class="login-subtitle">可审查的智能体工作台</p>

      <p v-if="configLoading" role="status" class="login-status">正在加载登录方式…</p>
      <template v-else>
        <form v-if="authState.emailEnabled" class="login-form" @submit.prevent="emailLogin">
          <label for="login-email">邮箱</label>
          <input id="login-email" ref="emailInput" v-model="email" type="email" autocomplete="email" required />
          <label for="login-email-code">验证码</label>
          <div class="login-code-row">
            <input id="login-email-code" ref="emailCodeInput" v-model="emailCode" inputmode="numeric" autocomplete="one-time-code" maxlength="6" @input="authState.error = ''" />
            <button type="button" class="login-secondary" :disabled="authState.busy || cooldown > 0" @click="openCaptcha('email')">{{ cooldown ? `${cooldown}秒后重试` : '获取验证码' }}</button>
          </div>
          <button type="submit" class="login-primary" :disabled="authState.busy">{{ authState.busy ? '登录中…' : '登录' }}</button>
        </form>

        <button v-if="authState.accessEnabled && !accessReady" type="button" :class="authState.emailEnabled ? 'login-secondary login-entry' : 'login-primary login-entry'" :disabled="authState.busy" @click="openCaptcha('access')">访问令牌登录</button>
        <form v-if="authState.accessEnabled && accessReady" class="login-access-form" @submit.prevent="accessLogin">
          <label for="login-access-code">访问令牌</label>
          <input id="login-access-code" ref="accessInput" v-model="accessCode" type="password" autocomplete="off" required />
          <button type="submit" class="login-primary" :disabled="authState.busy">{{ authState.busy ? '验证中…' : '访问登录' }}</button>
        </form>
        <p v-if="!authState.accessEnabled && !authState.emailEnabled && !authState.error" class="login-status">当前没有可用的登录方式。</p>
      </template>
      <div class="login-feedback" aria-live="polite">
        <p v-if="notice" role="status" class="login-status">{{ notice }}</p>
        <p v-if="authState.error && !captchaOpen" role="alert" class="form-error">{{ authState.error }}</p>
      </div>
    </section>

    <div v-if="captchaOpen" class="login-captcha-mask">
      <form class="login-captcha-card" role="dialog" aria-modal="true" aria-labelledby="captcha-heading" @keydown.esc.prevent="closeCaptcha" @submit.prevent="verifyCaptcha">
        <button type="button" class="login-captcha-close" aria-label="关闭安全验证" :disabled="verification.busy" @click="closeCaptcha">×</button>
        <h2 id="captcha-heading">安全验证</h2>
        <p>请输入图片中的字符后继续。</p>
        <img v-if="captchaImage(authState.challenge)" :src="captchaImage(authState.challenge)" alt="图片验证码" width="180" height="70" />
        <p v-else role="status">{{ authState.challengeLoading ? '验证码正在加载…' : '验证码加载失败，请换一张' }}</p>
        <input ref="captchaInput" v-model="captchaAnswer" aria-label="图片验证码" autocomplete="off" maxlength="20" placeholder="验证码" required />
        <p v-if="authState.error" role="alert" class="form-error">{{ authState.error }}</p>
        <div class="login-captcha-actions">
          <button type="button" class="login-secondary" :disabled="verification.busy || authState.challengeLoading" @click="openCaptcha(verification.action)">换一张</button>
          <button type="submit" class="login-primary" :disabled="verification.busy || authState.challengeLoading || !authState.challenge">{{ verification.busy ? '验证中…' : '继续' }}</button>
        </div>
      </form>
    </div>
  </main>
</template>
