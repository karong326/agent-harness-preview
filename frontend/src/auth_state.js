import {reactive} from 'vue';
import {createApi} from './api.js';
import {AuthState} from './auth.js';

let auth;
export const api = createApi({onUnauthorized: () => auth?.resetIdentityState()});
auth = reactive(new AuthState(api, {
  onReset: () => window.dispatchEvent(new Event('harness:identity-reset')),
}));
export const authState = auth;
