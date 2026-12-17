/**
 * API payload types (mirror of the FastAPI response models that the UI consumes).
 * Domain module: channels. Re-exported by `src/lib/types.ts`.
 */

/* ------------------------------------------------------------------ phase 3: channels, inbox, voice */
export type ChannelLabel = {
  channel: string;
  label: string;
  label_ar: string;
  enabled?: boolean;
  primary?: boolean;
};

export type FeatureFlag = {
  key: string;
  enabled: boolean;
  label_en: string;
  label_ar: string;
  description_en?: string;
  description_ar?: string;
  global_enabled?: boolean;
  default?: boolean;
};

export type ChannelState = ChannelLabel & {
  available: boolean;
  opted_in: boolean;
  reasons: string[];
  address_hint: string;
  has_address: boolean;
};

/** What the backend would actually use for this supplier right now, and why. */
export type ResolvedChannel = {
  supplier_id: string;
  supplier_name: string;
  supplier_name_ar: string;
  channel: string;
  channel_label: string;
  channel_label_ar: string;
  source: string;
  source_label: string;
  source_label_ar: string;
  available: boolean;
  opted_in: boolean;
  reasons: string[];
  candidates: ChannelState[];
  rfq_id: string | null;
  invitation_id: string | null;
};

export type SupplierChannels = {
  supplier_id: string;
  preferred_channel: string;
  secondary_channels: string[];
  preferred_language: string;
  channels: ChannelState[];
  resolved: ResolvedChannel;
};

export type RfqChannelRow = {
  supplier_id: string;
  supplier_name: string;
  supplier_name_ar: string;
  channel: string;
  channel_label: string;
  channel_label_ar: string;
  source: string;
  source_label: string;
  source_label_ar: string;
  available: boolean;
  opted_in: boolean;
  reasons: string[];
  comm_status: string;
  comm_status_label: string;
  comm_status_label_ar: string;
  invitations: number;
  replies: number;
  last_message_at: string | null;
  delivered_at: string | null;
  read_at: string | null;
  channel_override: string | null;
  /** What happened to the last outbound attempt: sent, failed, not_configured or manual. */
  delivery_outcome: string;
  delivery_transport: string;
  delivery_error: string;
  last_attempt_at: string;
};

export type EmailDeliveryState = {
  /** False when nothing can leave: no tenant mailbox and no deployment mailbox. */
  configured: boolean;
  transport: string;
  from_address: string;
  reason: string;
};

export type RfqChannels = {
  rfq_id: string;
  rfq_code: string;
  items: RfqChannelRow[];
  channels_in_use: string[];
  mixed_channels: boolean;
  email: EmailDeliveryState;
};

export type InboxMessage = {
  id: string;
  direction: "inbound" | "outbound";
  channel: string;
  channel_label: string;
  channel_label_ar: string;
  author_type: string;
  author_id: string | null;
  status: string;
  delivery_status: string;
  /** The recorded attempt: outcome, transport, error, provider id. */
  delivery?: { outcome?: string; transport?: string; error?: string; at?: string };
  delivery_error?: string;
  delivered_at: string | null;
  read_at: string | null;
  subject: string;
  body: string;
  body_ar: string;
  media_type: string;
  template_code: string;
  locale: string;
  created_at: string;
};

export type InboxThread = {
  thread_id: string;
  rfq_id: string;
  rfq_code: string;
  rfq_title: string;
  supplier_id: string;
  supplier_name: string;
  supplier_name_ar: string;
  current_channel: string;
  channels_used: string[];
  last_message: InboxMessage;
  last_message_at: string | null;
  message_count: number;
  inbound_count: number;
  outbound_count: number;
  comm_status: string;
  comm_status_label: string;
  comm_status_label_ar: string;
  awaiting_reply: boolean;
  preferred_channel: string;
};

export type InboxList = {
  items: InboxThread[];
  total: number;
  channels: string[];
  awaiting_reply: number;
  generated_at: string;
};

export type InboxThreadDetail = {
  thread_id: string;
  rfq_id: string;
  rfq_code: string;
  rfq_title: string;
  supplier_id: string;
  supplier_name: string;
  supplier_name_ar: string;
  current_channel: string;
  reply_channel: string;
  channels_used: string[];
  messages: InboxMessage[];
  events: ChannelEventView[];
  resolved_channel: {
    channel: string;
    channel_label: string;
    channel_label_ar: string;
    available: boolean;
    reasons: string[];
  } | null;
  comm_status: string;
};

export type ChannelEventView = {
  id: string;
  kind: string;
  channel: string;
  supplier_id?: string | null;
  actor_type: string;
  actor_id: string | null;
  detail: Record<string, unknown>;
  created_at: string | null;
};

export type MessageTemplateView = {
  id: string;
  code: string;
  kind: string;
  channel: string;
  locale: string;
  name: string;
  subject: string;
  body: string;
  whatsapp_template_name: string;
  version: number;
  description: string;
  variables: string[];
};

export type TemplateLibrary = {
  channels: { channel: string; label: string; label_ar: string; count: number }[];
  items: Record<string, MessageTemplateView[]>;
  total: number;
};

export type VoiceCallRow = {
  id: string;
  rfq_id: string;
  supplier_id: string;
  status: string;
  disclosure_played: boolean;
  consent_given: boolean;
  recording: boolean;
  duration_seconds: number;
  extracted_offer_id: string | null;
  blocked_turns: number;
  created_at: string | null;
};

export type VoiceTurn = {
  seq: number;
  speaker: string;
  text: string;
  text_ar?: string;
  topic: string;
  decision: string;
  block_code: string;
  reason: string;
};

export type VoiceCallDetail = {
  call_id: string;
  rfq_id: string;
  rfq_code: string;
  supplier_id: string;
  supplier_name: string;
  status: string;
  language: string;
  disclosure_played: boolean;
  consent_given: boolean;
  recording: boolean;
  duration_seconds: number;
  transcript: string;
  summary: string;
  turns: VoiceTurn[];
  policy_snapshot: {
    ai_agent?: {
      knowledge_version: string;
      topics_answered: string[];
      topics_blocked: string[];
      blocked_turns: number;
      guard: string;
    };
  };
  policy: { allowed_topics: string[]; blocked_topics: string[] };
  extraction_id: string | null;
  created_at: string;
};

export type AssistantAnswer = {
  ok: boolean;
  session_id?: string;
  intent: string;
  channel?: string;
  locale?: string;
  answer_en: string;
  answer_ar: string;
  data: Record<string, unknown>;
  citations: { type: string; id: string; code: string; label: string; link: string }[];
  blocked_code: string;
  can_act: false;
  requires?: string | null;
  asked_at: string;
  error?: string;
  codes?: string[];
};

export type AssistantSessionRow = {
  session_id: string;
  channel: string;
  locale: string;
  opened_at: string;
  first_question: string;
};

export type AssistantTurnView = {
  seq: number;
  role: "user" | "assistant";
  text: string;
  text_ar: string;
  intent: string;
  answer: Record<string, unknown>;
  citations: { type: string; id: string; code: string; label: string; link: string }[];
  blocked_code: string;
  at: string | null;
};

export type AssistantSessionDetail = {
  session_id: string;
  channel: string;
  locale: string;
  status: string;
  user_id?: string;
  roles: string[];
  permission_snapshot: string[];
  started_at: string | null;
  turns: AssistantTurnView[];
};

export type VoiceFeatures = {
  features: FeatureFlag[];
  provider: string;
  disclosure_required: boolean;
  recording_requires_consent: boolean;
};
