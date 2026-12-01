import {createRouter, createWebHistory} from 'vue-router';
import {authState} from './auth_state.js';
import {createIdentityGuard} from './admin_navigation.js';
import LoginView from './views/LoginView.vue';
import ChatView from './views/ChatView.vue';
import AdminView from './views/AdminView.vue';


export const router = createRouter({
  history: createWebHistory(),
  routes: [
    {path: '/', component: LoginView},
    {path: '/login', component: LoginView},
    {path: '/chat', component: ChatView, meta: {requiresAuth: true}},
    {path: '/admin', component: AdminView, meta: {requiresAuth: true}},
  ],
});

router.beforeEach(createIdentityGuard(authState));
