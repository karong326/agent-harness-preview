import {getToken} from './api.js';
import {identityHome} from './auth.js';

export function createIdentityGuard(auth) {
  return async to => {
    if (!getToken(auth.session)) return to.path === '/login' ? true : '/login';
    try {
      const identity = await auth.restoreIdentity();
      if (!identity) return to.path === '/login' ? true : '/login';
      const home = identityHome(identity);
      if (to.path === '/' || to.path === '/login' || (to.path === '/chat' && identity.role === 'admin')) return home;
      if (to.path === '/admin' && identity.role !== 'admin') return '/chat';
      return true;
    } catch (error) {
      // 身份服务不可用时，不能放行受保护页面。
      auth.error = error.status === 403 ? '当前账号无法访问此页面，请重新登录或联系管理员' : '无法确认登录状态，请稍后重试';
      return to.path === '/login' ? true : '/login';
    }
  };
}
