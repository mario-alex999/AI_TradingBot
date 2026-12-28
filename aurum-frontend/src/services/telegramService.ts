import { apiGet, apiPost } from './api';

/** The signed-in person's own Telegram chat for trade approvals (backend: /api/v1/telegram). */
export interface TelegramStatus {
  linked: boolean;
  telegramName: string | null;
  linkedAt: string | null;
  /** The server has a bot token. */
  available: boolean;
  /** Approve / Reject buttons work (the webhook secret is set). */
  buttons: boolean;
  canDecide: boolean;
  botUsername: string | null;
  accountScope: string[] | null;
}

export interface TelegramLinkCode {
  code: string;
  expiresAt: string;
  botUsername: string | null;
  link: string | null;
}

export const getTelegramStatus = (signal?: AbortSignal) => apiGet<TelegramStatus>('/telegram/link', { signal });
export const createTelegramLink = () => apiPost<TelegramLinkCode>('/telegram/link');
export const unlinkTelegram = () => apiPost<{ linked: boolean }>('/telegram/unlink');
