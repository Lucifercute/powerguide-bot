import { lang, t } from './i18n';
export type Summary = { id: number; number: number; title: string; status: string; origin: string; created_at: string };
export type Project = Summary & {
  revision: number; stage: string; description: string;
  deck?: { detected: string; chosen?: string | null };
  autopilot_minutes?: [number, number] | null;
  answers: Record<string, string>; max_slides?: number; questions: { key: string; text: string; brief?: string }[];
  sources: { position: number; name: string; comment: string }[]; sources_confirmed: boolean; notes: string[];
  pictures: Picture[]; pictures_hidden: {dropped: number; over: number; unread: number};
  slides: { number: number; text: string; title: string; type: string; content: string; missing: string[]; image: string | null; caption: string | null; source: string | null; fit: 'cover' | 'whole' | null; reason: string | null; picture: string | null; width: number | null; height: number | null }[];
  job: { id: number; action: string; status: string; progress: string; error: string | null; estimate?: string; overdue?: string } | null;
  busy: boolean; actions: string[]; backgrounds: { choice: string; url: string }[];
  can_change_background: boolean; reference: string | null; mode: string | null;
  standard_only?: boolean; reference_kind?: string | null; reference_name?: string;
  files: { kind: string; label: string; url: string }[];
  previews: { number: number; url: string }[]; text_report: string;
};
// Pictures for the slides on step 1: taken out of the source files (own=false) or added by the user.
export type Picture = { key: string; url: string; source: string; width: number; height: number; own: boolean; use: boolean };
export type Config = { dev_login: boolean; modes: string[]; max_slides: number; max_photo_slides: number; photo_min?: [number, number]; request_code_url?: string; slide_types: string[]; pro_message?: string; volume_choices?: string[]; volume_pro?: string; usage_choices?: string[]; support?: Support; about?: string; lang?: 'ru' | 'en' };
export type Support = { paypal: string; stars: number[] };
export type Me = { user_id: number; is_dev: boolean; is_guest?: boolean; name?: string; telegram?: boolean; generations_left?: number | null; generations_limit?: number | null; slide_limit?: number; volume_choices?: string[]; volume_pro?: string; lang?: 'ru' | 'en' };
export type Preset = { number: number; preview: string };
export class ApiError extends Error {
  constructor(public status: number, message: string) { super(message); }
}
export async function api<T>(path: string, options: RequestInit = {}): Promise<T> {
  const headers = new Headers(options.headers);
  if (options.body && !(options.body instanceof FormData)) headers.set('Content-Type', 'application/json');
  headers.set('Accept-Language', lang());  // before sign-in: the language shown; after: the account's wins
  const response = await fetch('/api/v1' + path, { ...options, headers, credentials: 'same-origin' });
  if (!response.ok) {
    const body = await response.json().catch(() => ({}));
    throw new ApiError(response.status, typeof body.detail === 'string' ? body.detail : t('Не удалось выполнить действие. Проверьте данные и повторите.'));
  }
  return response.status === 204 ? undefined as T : response.json();
}
// The activity log (22.12.2026): an error the person saw, a button pressed. Never in the way:
// a failed send is retried once, then dropped.
export function report(kind: 'error' | 'click', detail: string) {
  const send = () => fetch('/api/v1/events', { method: 'POST', headers: { 'Content-Type': 'application/json' }, credentials: 'same-origin',
    body: JSON.stringify({ kind, detail: detail.slice(0, 200) || '?' }) }).then(r => { if (r.status >= 500) throw new Error(); });
  send().catch(() => setTimeout(() => void send().catch(() => {}), 30000));
}
export const statusLabel = (status: string) => t({ in_progress: 'В работе', completed: 'Готово', cancelled: 'Отменена' }[status] || status);
