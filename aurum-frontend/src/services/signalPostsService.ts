import { apiGet, apiPost } from './api';

/** Trade-idea posts to the Telegram channel (backend: /api/v1/orchestration/signal-posts, docs/module08/SIGNAL_POSTS.md). */
export interface SignalPostsStatus {
  telegram: { enabled: boolean; configured: boolean; chat: string | null };
  whatsapp: { enabled: boolean; provider: string; configured: boolean };
}

export interface SignalPostResult {
  ideaId?: string;
  status: string;
  reason?: string;
  telegram?: { status: string; withChart?: boolean; messageId?: number | string | null; reason?: string };
}

export const getSignalPostsStatus = (signal?: AbortSignal) =>
  apiGet<SignalPostsStatus>('/orchestration/signal-posts/status', { signal });
export const sendSignalTestPost = () => apiPost<SignalPostResult>('/orchestration/signal-posts/test', {});
