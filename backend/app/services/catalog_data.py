"""Reference data shared by bootstrap, seed, migrations and runtime (no credentials)."""
from __future__ import annotations

CURRENCIES = [
    ("EGP", "Egyptian Pound", "جنيه مصري"), ("SAR", "Saudi Riyal", "ريال سعودي"),
    ("AED", "UAE Dirham", "درهم إماراتي"), ("KWD", "Kuwaiti Dinar", "دينار كويتي"),
    ("QAR", "Qatari Riyal", "ريال قطري"), ("USD", "US Dollar", "دولار أمريكي"),
    ("EUR", "Euro", "يورو"), ("CNY", "Chinese Yuan", "يوان صيني"),
    ("TRY", "Turkish Lira", "ليرة تركية"), ("INR", "Indian Rupee", "روبية هندية"),
    ("GBP", "British Pound", "جنيه إسترليني"),
]

# UNSPSC-based subset covering the pilot's categories (steel, packaging, lubricants,
# spare parts, electrical, PPE, chemicals, MRO).
TAXONOMY = [
    {"code": "30000000", "name": "Structures and Building Components", "name_ar": "هياكل ومكونات إنشائية",
     "parent_code": None, "level": 1, "keywords": ["steel", "حديد", "صلب"], "default_uom": "t"},
    {"code": "30102400", "name": "Rebar / Reinforcing Steel", "name_ar": "حديد تسليح",
     "parent_code": "30000000", "level": 2,
     "keywords": ["rebar", "rebar 12mm", "reinforcing steel", "bbs", "حديد تسليح", "حديد 12", "سيخ"],
     "default_uom": "t"},
    {"code": "30102300", "name": "Steel Sections and Beams", "name_ar": "قطاعات وكمرات حديد",
     "parent_code": "30000000", "level": 2, "keywords": ["beam", "i-beam", "angle", "كمرة", "زاوية", "ماسورة"],
     "default_uom": "t"},
    {"code": "30111600", "name": "Cement and Mortar", "name_ar": "أسمنت ومونة",
     "parent_code": "30000000", "level": 2, "keywords": ["cement", "أسمنت", "اسمنت", "opc", "كلنكر", "مونة"],
     "default_uom": "t"},
    {"code": "31000000", "name": "Manufacturing Components and Supplies", "name_ar": "مكونات ومستلزمات تصنيع",
     "parent_code": None, "level": 1, "keywords": ["components", "spare", "قطع غيار"], "default_uom": "pcs"},
    {"code": "31171500", "name": "Bearings", "name_ar": "رولمان بلي",
     "parent_code": "31000000", "level": 2, "keywords": ["bearing", "bearings", "رولمان", "بلي", "skf"],
     "default_uom": "pcs"},
    {"code": "31201500", "name": "V-Belts and Pulleys", "name_ar": "سيور وبكرات",
     "parent_code": "31000000", "level": 2, "keywords": ["belt", "v-belt", "pulley", "سير", "بكرة"],
     "default_uom": "pcs"},
    {"code": "40151500", "name": "Industrial Pumps", "name_ar": "مضخات صناعية",
     "parent_code": None, "level": 2, "keywords": ["pump", "مضخة", "طلمبة", "centrifugal"], "default_uom": "pcs"},
    {"code": "24101600", "name": "Lifting Equipment", "name_ar": "معدات رفع",
     "parent_code": None, "level": 2, "keywords": ["hoist", "crane", "sling", "ونش", "رافعة", "سلك"],
     "default_uom": "pcs"},
    {"code": "24000000", "name": "Material Handling and Storage", "name_ar": "مناولة وتخزين",
     "parent_code": None, "level": 1, "keywords": ["pallet", "racking", "بالتة", "رفوف"], "default_uom": "pcs"},
    {"code": "24112000", "name": "Packaging Materials", "name_ar": "مواد تعبئة وتغليف",
     "parent_code": "24000000", "level": 2,
     "keywords": ["packaging", "stretch film", "carton", "shrink", "تغليف", "كرتون", "استرتش", "شرنك"],
     "default_uom": "roll"},
    {"code": "24121700", "name": "Woven Bags and Sacks", "name_ar": "شكائر وأكياس منسوجة",
     "parent_code": "24000000", "level": 2, "keywords": ["bag", "pp bag", "sack", "شيكارة", "كيس", "خيش"],
     "default_uom": "pcs"},
    {"code": "12180000", "name": "Lubricants and Greases", "name_ar": "زيوت وشحوم",
     "parent_code": None, "level": 2,
     "keywords": ["lubricant", "grease", "oil", "gear oil", "زيت", "شحم", "تزييت"], "default_uom": "l" },
    {"code": "15120000", "name": "Fuels", "name_ar": "وقود",
     "parent_code": None, "level": 2, "keywords": ["diesel", "fuel", "سولار", "ديزل", "بنزين"], "default_uom": "l"},
    {"code": "39000000", "name": "Electrical Systems and Lighting", "name_ar": "أنظمة كهربائية وإضاءة",
     "parent_code": None, "level": 1, "keywords": ["electrical", "كهرباء", "إضاءة"], "default_uom": "pcs"},
    {"code": "39121600", "name": "Circuit Breakers and Protection", "name_ar": "قواطع وحماية",
     "parent_code": "39000000", "level": 2,
     "keywords": ["breaker", "mcb", "contactor", "relay", "قاطع", "كونتاكتور", "اوفرلود", "ريلاي"],
     "default_uom": "pcs"},
    {"code": "39112000", "name": "Cables and Wiring", "name_ar": "كابلات وأسلاك",
     "parent_code": "39000000", "level": 2, "keywords": ["cable", "wire", "كابل", "سلك", "nyy"], "default_uom": "m"},
    {"code": "39131500", "name": "Industrial Lighting", "name_ar": "إضاءة صناعية",
     "parent_code": "39000000", "level": 2, "keywords": ["lamp", "led", "light", "لمبة", "ليد", "كشاف"],
     "default_uom": "pcs"},
    {"code": "47000000", "name": "Cleaning and Hygiene", "name_ar": "تنظيف ونظافة",
     "parent_code": None, "level": 1, "keywords": ["cleaning", "hygiene", "تنظيف"], "default_uom": "l"},
    {"code": "53131600", "name": "Personal Protective Equipment", "name_ar": "معدات حماية شخصية",
     "parent_code": None, "level": 2,
     "keywords": ["ppe", "helmet", "gloves", "safety shoes", "خوذة", "قفاز", "حماية", "جزمة سلامة"],
     "default_uom": "pcs"},
    {"code": "12352100", "name": "Industrial Chemicals", "name_ar": "كيماويات صناعية",
     "parent_code": None, "level": 2,
     "keywords": ["chemical", "caustic soda", "acid", "resin", "كيماويات", "صودا", "حمض", "راتنج"],
     "default_uom": "kg"},
    {"code": "27000000", "name": "Tools and General Machinery", "name_ar": "عدد وآلات عامة",
     "parent_code": None, "level": 1, "keywords": ["tools", "عدد", "أدوات"], "default_uom": "pcs"},
    {"code": "27112100", "name": "Hand Tools", "name_ar": "عدد يدوية",
     "parent_code": "27000000", "level": 2, "keywords": ["wrench", "drill", "hand tool", "مفتاح", "شاكوش"],
     "default_uom": "pcs"},
    {"code": "40141700", "name": "Valves and Fittings", "name_ar": "محابس ووصلات",
     "parent_code": None, "level": 2, "keywords": ["valve", "fitting", "flange", "محبس", "فلانشة", "كوع"],
     "default_uom": "pcs"},
]

UNIT_CONVERSIONS = [
    ("t", "kg", "1000", "mass"), ("kg", "t", "0.001", "mass"), ("lb", "kg", "0.45359237", "mass"),
    ("kg", "lb", "2.20462262", "mass"), ("t", "lb", "2204.62262", "mass"),
    ("m", "ft", "3.280839895", "length"), ("ft", "m", "0.3048", "length"),
    ("m", "cm", "100", "length"), ("cm", "mm", "10", "length"),
    ("l", "ml", "1000", "volume"), ("m3", "l", "1000", "volume"),
    ("doz", "pcs", "12", "count"), ("pcs", "doz", "0.0833333333", "count"),
    ("bag", "pcs", "1", "count"), ("roll", "pcs", "1", "count"), ("drum", "l", "208", "volume"),
]

CATEGORIES = [
    {"code": "STEEL", "name": "Steel & Rebar", "name_ar": "حديد وصلب", "taxonomy_code": "30102400",
     "weights": {"price": 0.45, "lead_time": 0.2, "quality": 0.2, "terms": 0.05, "risk": 0.1}},
    {"code": "PACKAGING", "name": "Packaging", "name_ar": "تغليف", "taxonomy_code": "24112000",
     "weights": {"price": 0.4, "lead_time": 0.25, "quality": 0.2, "terms": 0.05, "risk": 0.1}},
    {"code": "LUBRICANTS", "name": "Lubricants", "name_ar": "زيوت وشحوم", "taxonomy_code": "12180000",
     "weights": {"price": 0.45, "lead_time": 0.2, "quality": 0.2, "terms": 0.05, "risk": 0.1}},
    {"code": "SPARE_PARTS", "name": "Spare Parts", "name_ar": "قطع غيار", "taxonomy_code": "31171500",
     "weights": {"price": 0.3, "lead_time": 0.25, "quality": 0.25, "terms": 0.05, "risk": 0.15}},
    {"code": "ELECTRICAL", "name": "Electrical", "name_ar": "كهرباء", "taxonomy_code": "39121600",
     "weights": {"price": 0.35, "lead_time": 0.2, "quality": 0.25, "terms": 0.05, "risk": 0.15}},
    {"code": "MRO", "name": "MRO & General", "name_ar": "مستلزمات عامة", "taxonomy_code": "27000000",
     "weights": {"price": 0.4, "lead_time": 0.2, "quality": 0.2, "terms": 0.1, "risk": 0.1}},
]

PLANS = [
    {"code": "starter", "name": "Starter", "price_monthly": "490", "currency": "USD",
     "limits": {"users": 5, "rfqs_per_month": 30, "messages_per_month": 500, "llm_tokens_per_month": 2_000_000,
                "voice_minutes_per_month": 0},
     "features": ["email", "web_form", "1 plant"]},
    {"code": "growth", "name": "Growth", "price_monthly": "1490", "currency": "USD",
     "limits": {"users": 25, "rfqs_per_month": 200, "messages_per_month": 5000,
                "llm_tokens_per_month": 15_000_000, "voice_minutes_per_month": 200},
     "features": ["email", "whatsapp", "web_form", "voice", "discovery", "split_award", "5 plants"]},
    {"code": "enterprise", "name": "Enterprise", "price_monthly": "3900", "currency": "USD",
     "limits": {"users": 200, "rfqs_per_month": 2000, "messages_per_month": 50000,
                "llm_tokens_per_month": 100_000_000, "voice_minutes_per_month": 2000},
     "features": ["all channels", "SSO", "self-hosted LLM", "on-premise", "unlimited plants", "SLA"]},
]

DEFAULT_TEMPLATES = [
    {
        "code": "rfq_invitation", "channel": "email", "locale": "ar", "name": "دعوة لطلب عرض سعر",
        "subject": "طلب عرض سعر {{rfq_code}} - {{title}}",
        "body": (
            "السيد/{{supplier_name}} المحترم،\n\n"
            "تتشرف شركة {{tenant_name}} بدعوتكم لتقديم عرض سعر لـ: {{title}}.\n"
            "رقم الطلب: {{rfq_code}}\n"
            "الكمية: {{quantity_summary}}\n"
            "موعد الإغلاق: {{deadline}}\n"
            "شروط التسليم: {{incoterm}} - {{delivery_location}}\n"
            "شروط السداد: {{payment_terms}}\n\n"
            "يمكنكم تقديم العرض عبر الرابط التالي دون الحاجة إلى حساب:\n{{web_form_url}}\n\n"
            "مع خالص التقدير،\n{{buyer_name}}\n{{tenant_name}}"
        ),
        "whatsapp_template_name": "",
    },
    {
        "code": "rfq_invitation", "channel": "email", "locale": "en", "name": "RFQ invitation",
        "subject": "Request for Quotation {{rfq_code}} - {{title}}",
        "body": (
            "Dear {{supplier_name}},\n\n"
            "{{tenant_name}} invites you to quote for: {{title}}.\n"
            "RFQ: {{rfq_code}}\nQuantity: {{quantity_summary}}\nDeadline: {{deadline}}\n"
            "Delivery: {{incoterm}} - {{delivery_location}}\nPayment terms: {{payment_terms}}\n\n"
            "Submit your offer through this secure link (no account needed):\n{{web_form_url}}\n\n"
            "Best regards,\n{{buyer_name}}\n{{tenant_name}}"
        ),
        "whatsapp_template_name": "",
    },
    {
        "code": "rfq_invitation", "channel": "whatsapp", "locale": "ar", "name": "دعوة واتساب",
        "subject": "", "body": (
            "مرحباً {{supplier_name}}، {{tenant_name}} تطلب عرض سعر لـ {{title}} ({{rfq_code}}). "
            "الموعد النهائي {{deadline}}. قدّم عرضك: {{web_form_url}}"
        ),
        "whatsapp_template_name": "rfq_invitation_ar",
    },
    {
        "code": "reminder", "channel": "email", "locale": "ar", "name": "تذكير",
        "subject": "تذكير: عرض السعر {{rfq_code}}",
        "body": (
            "السيد/{{supplier_name}}،\nنود التذكير بأن موعد تقديم عرض السعر للطلب {{rfq_code}} هو {{deadline}}.\n"
            "نرجو إرسال عرضكم عبر: {{web_form_url}}\n\nشكراً،\n{{tenant_name}}"
        ),
    },
    {
        "code": "missing_info", "channel": "email", "locale": "ar", "name": "طلب معلومات ناقصة",
        "subject": "استكمال عرض السعر {{rfq_code}}",
        "body": (
            "السيد/{{supplier_name}},\nشكراً لعرضكم. لتتمكن من المقارنة، نحتاج المعلومات التالية:\n{{missing_fields}}\n"
            "مع التقدير،\n{{tenant_name}}"
        ),
    },
    {
        "code": "counter_offer", "channel": "email", "locale": "ar", "name": "عرض مقابل",
        "subject": "عرض مقابل - {{rfq_code}}",
        "body": "السيد/{{supplier_name}},\n{{message_body}}\nمع التقدير،\n{{buyer_name}}\n{{tenant_name}}",
    },
    # ---------------------------------------------------------------- phase 3: WhatsApp first
    {
        "code": "rfq_invitation", "channel": "whatsapp", "locale": "en", "name": "WhatsApp invitation",
        "subject": "", "body": (
            "Hello {{supplier_name}}, {{tenant_name}} is requesting a quotation for {{title}} "
            "({{rfq_code}}). Deadline {{deadline}}. Reply here with your unit price, lead time and "
            "offer validity, or submit through: {{web_form_url}}"
        ),
        "whatsapp_template_name": "rfq_invitation_en",
    },
    {
        "code": "reminder", "channel": "whatsapp", "locale": "ar", "name": "تذكير واتساب",
        "subject": "", "body": (
            "تذكير ودّي {{supplier_name}}: عرض السعر {{rfq_code}} يُغلق {{deadline}}. "
            "يسعدنا استلام سعرك ومدة التوريد هنا، أو عبر {{web_form_url}}"
        ),
        "whatsapp_template_name": "reminder_ar",
    },
    {
        "code": "reminder", "channel": "whatsapp", "locale": "en", "name": "WhatsApp reminder",
        "subject": "", "body": (
            "A quick reminder {{supplier_name}}: RFQ {{rfq_code}} closes on {{deadline}}. "
            "Reply with your price and lead time here, or via {{web_form_url}}"
        ),
        "whatsapp_template_name": "reminder_en",
    },
    {
        "code": "reminder", "channel": "email", "locale": "en", "name": "Reminder",
        "subject": "Reminder: RFQ {{rfq_code}}",
        "body": (
            "Dear {{supplier_name}},\nThis is a reminder that RFQ {{rfq_code}} closes on {{deadline}}.\n"
            "Please send your offer through {{web_form_url}}.\n\nThank you,\n{{tenant_name}}"
        ),
    },
    {
        "code": "counter_offer", "channel": "whatsapp", "locale": "ar", "name": "عرض مقابل واتساب",
        "subject": "", "body": "{{supplier_name}}، بخصوص {{rfq_code}}: {{message_body}} — {{buyer_name}}، {{tenant_name}}",
        "whatsapp_template_name": "counter_offer_ar",
    },
    {
        "code": "counter_offer", "channel": "whatsapp", "locale": "en", "name": "WhatsApp counter-offer",
        "subject": "", "body": "{{supplier_name}}, regarding {{rfq_code}}: {{message_body}} — {{buyer_name}}, {{tenant_name}}",
        "whatsapp_template_name": "counter_offer_en",
    },
    {
        "code": "counter_offer", "channel": "email", "locale": "en", "name": "Counter-offer",
        "subject": "Counter-offer - {{rfq_code}}",
        "body": "Dear {{supplier_name}},\n{{message_body}}\nBest regards,\n{{buyer_name}}\n{{tenant_name}}",
    },
    {
        "code": "quote_request", "channel": "whatsapp", "locale": "ar", "name": "طلب عرض سعر منظم",
        "subject": "", "body": (
            "بخصوص {{rfq_code}}، نحتاج ثلاثة أرقام فقط: سعر الوحدة، مدة التوريد بالأيام، وصلاحية العرض. "
            "الشروط: {{payment_terms}} — التسليم {{delivery_location}}."
        ),
        "whatsapp_template_name": "quote_request_ar",
    },
    {
        "code": "quote_request", "channel": "whatsapp", "locale": "en", "name": "Structured quote request",
        "subject": "", "body": (
            "For {{rfq_code}} we need three numbers: unit price, lead time in days, and offer validity. "
            "Terms: {{payment_terms}} — delivery {{delivery_location}}."
        ),
        "whatsapp_template_name": "quote_request_en",
    },
    {
        "code": "missing_info", "channel": "whatsapp", "locale": "ar", "name": "استكمال بيانات واتساب",
        "subject": "", "body": (
            "شكراً {{supplier_name}} على العرض. لنستطيع المقارنة نحتاج: {{missing_fields}}. "
            "يمكنك الرد هنا مباشرة."
        ),
        "whatsapp_template_name": "missing_info_ar",
    },
    {
        "code": "missing_info", "channel": "whatsapp", "locale": "en", "name": "WhatsApp missing info",
        "subject": "", "body": (
            "Thank you {{supplier_name}}. To compare offers we still need: {{missing_fields}}. "
            "You can reply here."
        ),
        "whatsapp_template_name": "missing_info_en",
    },
    # ---------------------------------------------------------------- phase 3: voice scripts
    {
        "code": "voice_script", "channel": "voice", "locale": "ar", "name": "نص مكالمة آلية",
        "subject": "", "body": (
            "[إفصاح] {{disclosure}}\n"
            "[الطلب] {{tenant_name}} بخصوص {{rfq_code}}: {{quantity_summary}}. الموعد النهائي {{deadline}}.\n"
            "[المطلوب] سعر الوحدة، مدة التوريد، صلاحية العرض، وشروط السداد.\n"
            "[مسموح] أسئلة عن المواصفات كما هي مكتوبة، وشركاء الشروط المعلنة فقط.\n"
            "[ممنوع] أسعار المنافسين، أي التزام أو قبول، أو تغيير المواصفات.\n"
            "[الإغلاق] شكراً، سيصلك تأكيد مكتوب على واتساب."
        ),
    },
    {
        "code": "voice_script", "channel": "voice", "locale": "en", "name": "AI call script",
        "subject": "", "body": (
            "[Disclosure] {{disclosure}}\n"
            "[Request] {{tenant_name}} regarding {{rfq_code}}: {{quantity_summary}}. Deadline {{deadline}}.\n"
            "[Ask for] unit price, lead time, offer validity and payment terms.\n"
            "[Allowed] questions about the specification as written, and published terms only.\n"
            "[Forbidden] competitor prices, any commitment or acceptance, or a specification change.\n"
            "[Close] Thank you, a written confirmation follows on WhatsApp."
        ),
    },
    {
        "code": "clarification", "channel": "whatsapp", "locale": "ar", "name": "استيضاح واتساب",
        "subject": "", "body": "{{supplier_name}}، بخصوص {{rfq_code}}: {{question}} — {{buyer_name}}، {{tenant_name}}",
        "whatsapp_template_name": "clarification_ar",
    },
]

COUNTRY_CALL_POLICIES = [
    {"country": "EG", "allowed_hours_start": 9, "allowed_hours_end": 17,
     "recording_consent_mode": "explicit",
     "disclosure_text_en": "Hello, this is an AI assistant calling on behalf of the buyer to collect a quotation. This call may be recorded if you agree.",
     "disclosure_text_ar": "أهلاً بحضرتك، أنا مساعد ذكاء اصطناعي بسم الله الرحمن الرحيم بتكلم نيابة عن جهة الشراء لجمع عرض سعر. المكالمة قد يتم تسجيلها لو حضرتك موافق.",
     "max_call_seconds": 480},
    {"country": "SA", "allowed_hours_start": 9, "allowed_hours_end": 17,
     "recording_consent_mode": "explicit",
     "disclosure_text_en": "Hello, this is an AI assistant calling on behalf of the buyer. Do you consent to this call being recorded?",
     "disclosure_text_ar": "مرحباً، أنا مساعد ذكاء اصطناعي أتصل نيابة عن جهة الشراء. هل توافق على تسجيل المكالمة؟",
     "max_call_seconds": 420},
    {"country": "AE", "allowed_hours_start": 9, "allowed_hours_end": 18,
     "recording_consent_mode": "explicit",
     "disclosure_text_en": "Hello, this is an AI assistant calling on behalf of the buyer. Do you consent to recording?",
     "disclosure_text_ar": "مرحباً، أنا مساعد ذكاء اصطناعي أتصل نيابة عن جهة الشراء. هل توافق على التسجيل؟",
     "max_call_seconds": 420},
]

# Duty / VAT profiles used for landed cost (FR-RES-4). Configurable by Admin.
DUTY_PROFILES = [
    {"country": "EG", "vat_rate": "0.14", "duty_rate_default": "0.05",
     "duty_rates": {"STEEL": "0.10", "PACKAGING": "0.20", "LUBRICANTS": "0.30", "SPARE_PARTS": "0.05",
                    "ELECTRICAL": "0.10", "MRO": "0.15"}},
    {"country": "SA", "vat_rate": "0.15", "duty_rate_default": "0.05",
     "duty_rates": {"STEEL": "0.05", "PACKAGING": "0.10", "LUBRICANTS": "0.20", "SPARE_PARTS": "0.05",
                    "ELECTRICAL": "0.08", "MRO": "0.10"}},
    {"country": "AE", "vat_rate": "0.05", "duty_rate_default": "0.05", "duty_rates": {}},
]

#: The demo tenant's suppliers, written the way an Egyptian procurement department's master data
#: looks: a trading or manufacturing firm per category, its governorate and industrial zone, a
#: landline or a mobile in the prefixes that market uses, and the two numbers a buyer checks before
#: treating a quote as a quote - the tax registration number (nine digits, also the VAT number) and
#: the commercial register number with the office that issued it.
#:
#: **Every firm here is invented.** No name, tax number, register number, address or phone belongs to
#: a real company: the prices on the market belong to real firms whose registrations are their own
#: business, and a demo that carried them would be publishing somebody's tax record. The names are
#: built from the idiom of the market (a place plus what the firm does), the registration numbers
#: follow the published formats, and every row is labelled `demo_data` with a note a client can read.
DEMO_SUPPLIERS = [
    # --- steel: rolling mills and rebar traders ------------------------------------------------
    {"name": "Delta Steel Rolling", "name_ar": "دلتا للصلب والدرفلة",
     "legal_name": "Delta Steel Rolling Co. (S.A.E.)", "country": "EG",
     "city": "6th of October", "city_ar": "السادس من أكتوبر", "category": "STEEL", "score": 88,
     "address": "المنطقة الصناعية الرابعة، قطعة 118، السادس من أكتوبر، الجيزة",
     "governorate": "Giza", "governorate_ar": "الجيزة",
     "vat_id": "214-583-901", "commercial_registry_no": "1184327",
     "website": "https://delta-steel.example.com", "email": "sales@delta-steel.example.com",
     "phone": "+20 2 3836 4471", "language": "ar"},
    {"name": "Sharqia Rebar Trading", "name_ar": "الشرقية لتجارة حديد التسليح",
     "legal_name": "Sharqia Rebar Trading Co.", "country": "EG",
     "city": "10th of Ramadan", "city_ar": "العاشر من رمضان", "category": "STEEL", "score": 82,
     "address": "المنطقة الصناعية A1، قطعة 47، العاشر من رمضان، الشرقية",
     "governorate": "Sharqia", "governorate_ar": "الشرقية",
     "vat_id": "308-471-265", "commercial_registry_no": "4471902",
     "website": "https://sharqia-rebar.example.com", "email": "offers@sharqia-rebar.example.com",
     "phone": "+20 55 436 2210", "language": "ar"},
    {"name": "Amreya Steel Works", "name_ar": "مصنع العامرية للصلب",
     "legal_name": "Amreya Steel Works Co.", "country": "EG",
     "city": "Alexandria", "city_ar": "الإسكندرية", "category": "STEEL", "score": 79,
     "address": "المنطقة الصناعية بالعامرية، قطعة 22، الإسكندرية",
     "governorate": "Alexandria", "governorate_ar": "الإسكندرية",
     "vat_id": "197-264-538", "commercial_registry_no": "884615",
     "website": "https://amreya-steel.example.com", "email": "rfq@amreya-steel.example.com",
     "phone": "+20 3 4290 118", "language": "ar"},
    {"name": "Al-Fostat Metals", "name_ar": "الفسطاط للمعادن",
     "legal_name": "Al-Fostat Metals Trading Co.", "country": "EG",
     "city": "Helwan", "city_ar": "حلوان", "category": "STEEL", "score": 76,
     "address": "المنطقة الصناعية بحلوان، شارع المصانع، القاهرة",
     "governorate": "Cairo", "governorate_ar": "القاهرة",
     "vat_id": "255-908-374", "commercial_registry_no": "2367418",
     "website": "https://alfostat-metals.example.com", "email": "sales@alfostat-metals.example.com",
     "phone": "+20 10 4478 3921", "language": "ar"},
    {"name": "Badr Rolling Mills", "name_ar": "مصانع بدر للدرفلة",
     "legal_name": "Badr Rolling Mills Co.", "country": "EG",
     "city": "Badr City", "city_ar": "مدينة بدر", "category": "STEEL", "score": 74,
     "address": "المنطقة الصناعية الثالثة، قطعة 9، مدينة بدر، القاهرة",
     "governorate": "Cairo", "governorate_ar": "القاهرة",
     "vat_id": "341-672-089", "commercial_registry_no": "3055914",
     "website": "https://badr-rolling.example.com", "email": "info@badr-rolling.example.com",
     "phone": "+20 11 2290 6634", "language": "ar"},
    # --- packaging -----------------------------------------------------------------------------
    {"name": "Obour Packaging Industries", "name_ar": "العبور لصناعات التغليف",
     "legal_name": "Obour Packaging Industries Co.", "country": "EG",
     "city": "Obour", "city_ar": "العبور", "category": "PACKAGING", "score": 84,
     "address": "المنطقة الصناعية الأولى، قطعة 63، العبور، القليوبية",
     "governorate": "Qalyubia", "governorate_ar": "القليوبية",
     "vat_id": "288-145-760", "commercial_registry_no": "512308",
     "website": "https://obour-pack.example.com", "email": "sales@obour-pack.example.com",
     "phone": "+20 12 7781 2045", "language": "ar"},
    {"name": "Delta Film and Carton", "name_ar": "دلتا للفيلم والكرتون",
     "legal_name": "Delta Film and Carton Co.", "country": "EG",
     "city": "Tanta", "city_ar": "طنطا", "category": "PACKAGING", "score": 77,
     "address": "المنطقة الصناعية، طريق طنطا المحلة، الغربية",
     "governorate": "Gharbia", "governorate_ar": "الغربية",
     "vat_id": "263-817-402", "commercial_registry_no": "771246",
     "website": "https://delta-film.example.com", "email": "info@delta-film.example.com",
     "phone": "+20 40 331 5872", "language": "ar"},
    {"name": "Borg El Arab Plastics", "name_ar": "برج العرب للبلاستيك",
     "legal_name": "Borg El Arab Plastics Co.", "country": "EG",
     "city": "Borg El Arab", "city_ar": "برج العرب", "category": "PACKAGING", "score": 72,
     "address": "المنطقة الصناعية الثانية، قطعة 31، برج العرب، الإسكندرية",
     "governorate": "Alexandria", "governorate_ar": "الإسكندرية",
     "vat_id": "175-430-928", "commercial_registry_no": "902357",
     "website": "https://borg-plastics.example.com", "email": "sales@borg-plastics.example.com",
     "phone": "+20 3 4590 332", "language": "ar"},
    {"name": "Nile Stretch Film", "name_ar": "النيل للاسترتش فيلم",
     "legal_name": "Nile Stretch Film Co.", "country": "EG",
     "city": "Sadat City", "city_ar": "مدينة السادات", "category": "PACKAGING", "score": 69,
     "address": "المنطقة الصناعية الثالثة، قطعة 12، مدينة السادات، المنوفية",
     "governorate": "Menoufia", "governorate_ar": "المنوفية",
     "vat_id": "229-664-157", "commercial_registry_no": "640882",
     "website": "https://nile-stretch.example.com", "email": "sales@nile-stretch.example.com",
     "phone": "+20 48 261 4470", "language": "ar"},
    # --- lubricants ----------------------------------------------------------------------------
    {"name": "Al-Nasr Oil Blending", "name_ar": "النصر لخلط الزيوت",
     "legal_name": "Al-Nasr Oil Blending Co.", "country": "EG",
     "city": "Alexandria", "city_ar": "الإسكندرية", "category": "LUBRICANTS", "score": 90,
     "address": "المنطقة الصناعية بالعامرية، طريق الإسكندرية مرسى مطروح، الإسكندرية",
     "governorate": "Alexandria", "governorate_ar": "الإسكندرية",
     "vat_id": "163-759-284", "commercial_registry_no": "834107",
     "website": "https://alnasr-oils.example.com", "email": "b2b@alnasr-oils.example.com",
     "phone": "+20 3 4275 660", "language": "ar"},
    {"name": "Cairo Lubricants House", "name_ar": "دار القاهرة للزيوت والشحوم",
     "legal_name": "Cairo Lubricants House Co.", "country": "EG",
     "city": "Shubra El-Kheima", "city_ar": "شبرا الخيمة", "category": "LUBRICANTS", "score": 71,
     "address": "شارع 15 مايو، شبرا الخيمة، القليوبية",
     "governorate": "Qalyubia", "governorate_ar": "القليوبية",
     "vat_id": "276-395-810", "commercial_registry_no": "487209",
     "website": "https://cairo-lub.example.com", "email": "quotes@cairo-lub.example.com",
     "phone": "+20 2 4221 8876", "language": "ar"},
    {"name": "Misr Industrial Greases", "name_ar": "مصر للشحوم الصناعية",
     "legal_name": "Misr Industrial Greases Co.", "country": "EG",
     "city": "10th of Ramadan", "city_ar": "العاشر من رمضان", "category": "LUBRICANTS", "score": 75,
     "address": "المنطقة الصناعية B2، قطعة 88، العاشر من رمضان، الشرقية",
     "governorate": "Sharqia", "governorate_ar": "الشرقية",
     "vat_id": "317-502-946", "commercial_registry_no": "455631",
     "website": "https://misr-greases.example.com", "email": "sales@misr-greases.example.com",
     "phone": "+20 55 441 7788", "language": "ar"},
    # --- spare parts ---------------------------------------------------------------------------
    {"name": "Helwan Bearings and Parts", "name_ar": "حلوان للرولمان وقطع الغيار",
     "legal_name": "Helwan Bearings and Parts Co.", "country": "EG",
     "city": "Helwan", "city_ar": "حلوان", "category": "SPARE_PARTS", "score": 86,
     "address": "شارع المصانع، حلوان، القاهرة",
     "governorate": "Cairo", "governorate_ar": "القاهرة",
     "vat_id": "192-846-375", "commercial_registry_no": "2196648",
     "website": "https://helwan-bearings.example.com", "email": "sales@helwan-bearings.example.com",
     "phone": "+20 2 2556 4402", "language": "ar"},
    {"name": "Cairo Bearing House", "name_ar": "دار القاهرة للرولمان",
     "legal_name": "Cairo Bearing House Co.", "country": "EG",
     "city": "Giza", "city_ar": "الجيزة", "category": "SPARE_PARTS", "score": 80,
     "address": "٣١ شارع مراد، الجيزة",
     "governorate": "Giza", "governorate_ar": "الجيزة",
     "vat_id": "238-719-604", "commercial_registry_no": "1268375",
     "website": "https://cairo-bearings.example.com", "email": "info@cairo-bearings.example.com",
     "phone": "+20 10 2287 4419", "language": "ar"},
    {"name": "Sadat Spare Parts", "name_ar": "مدينة السادات لقطع الغيار",
     "legal_name": "Sadat Spare Parts Co.", "country": "EG",
     "city": "Sadat City", "city_ar": "مدينة السادات", "category": "SPARE_PARTS", "score": 73,
     "address": "المنطقة الصناعية الأولى، قطعة 55، مدينة السادات، المنوفية",
     "governorate": "Menoufia", "governorate_ar": "المنوفية",
     "vat_id": "247-083-591", "commercial_registry_no": "617330",
     "website": "https://sadat-parts.example.com", "email": "sales@sadat-parts.example.com",
     "phone": "+20 48 271 5590", "language": "ar"},
    # --- electrical ----------------------------------------------------------------------------
    {"name": "Nile Electrical Supplies", "name_ar": "النيل للتوريدات الكهربائية",
     "legal_name": "Nile Electrical Supplies Co.", "country": "EG",
     "city": "Giza", "city_ar": "الجيزة", "category": "ELECTRICAL", "score": 83,
     "address": "٥ شارع التحرير، الدقي، الجيزة",
     "governorate": "Giza", "governorate_ar": "الجيزة",
     "vat_id": "205-618-472", "commercial_registry_no": "1349220",
     "website": "https://nile-electrical.example.com", "email": "rfq@nile-electrical.example.com",
     "phone": "+20 15 5573 8812", "language": "ar"},
    {"name": "Giza Switchgear", "name_ar": "الجيزة للوحات الكهربائية",
     "legal_name": "Giza Switchgear Co.", "country": "EG",
     "city": "Abu Rawash", "city_ar": "أبو رواش", "category": "ELECTRICAL", "score": 78,
     "address": "المنطقة الصناعية بأبو رواش، قطعة 6، الجيزة",
     "governorate": "Giza", "governorate_ar": "الجيزة",
     "vat_id": "221-957-308", "commercial_registry_no": "1450938",
     "website": "https://giza-switchgear.example.com", "email": "sales@giza-switchgear.example.com",
     "phone": "+20 2 3539 1140", "language": "ar"},
    # --- MRO and general -----------------------------------------------------------------------
    {"name": "Ramadan Industrial Supplies", "name_ar": "رمضان للتوريدات الصناعية",
     "legal_name": "Ramadan Industrial Supplies Co.", "country": "EG",
     "city": "10th of Ramadan", "city_ar": "العاشر من رمضان", "category": "MRO", "score": 81,
     "address": "المنطقة الصناعية C1، قطعة 24، العاشر من رمضان، الشرقية",
     "governorate": "Sharqia", "governorate_ar": "الشرقية",
     "vat_id": "329-486-015", "commercial_registry_no": "461207",
     "website": "https://ramadan-supplies.example.com", "email": "info@ramadan-supplies.example.com",
     "phone": "+20 55 439 6602", "language": "ar"},
    {"name": "Port Said Trading House", "name_ar": "بيت توريدات بورسعيد",
     "legal_name": "Port Said Trading House Co.", "country": "EG",
     "city": "Port Said", "city_ar": "بورسعيد", "category": "MRO", "score": 74,
     "address": "شارع الجمهورية، بورسعيد",
     "governorate": "Port Said", "governorate_ar": "بورسعيد",
     "vat_id": "184-376-250", "commercial_registry_no": "293814",
     "website": "https://portsaid-trading.example.com", "email": "sales@portsaid-trading.example.com",
     "phone": "+20 66 332 7741", "language": "ar"},
    {"name": "Egypt Safety Equipment", "name_ar": "مصر لمعدات السلامة",
     "legal_name": "Egypt Safety Equipment Co.", "country": "EG",
     "city": "Cairo", "city_ar": "القاهرة", "category": "MRO", "score": 70,
     "address": "٨ شارع مصطفى النحاس، مدينة نصر، القاهرة",
     "governorate": "Cairo", "governorate_ar": "القاهرة",
     "vat_id": "259-704-183", "commercial_registry_no": "2274851",
     "website": "https://egypt-safety.example.com", "email": "sales@egypt-safety.example.com",
     "phone": "+20 12 2340 7761", "language": "ar"},
    {"name": "Alexandria Industrial Supplies", "name_ar": "الإسكندرية للتوريدات الصناعية",
     "legal_name": "Alexandria Industrial Supplies Co.", "country": "EG",
     "city": "Alexandria", "city_ar": "الإسكندرية", "category": "MRO", "score": 80,
     "address": "المنطقة الصناعية بالعامرية، قطعة 44، الإسكندرية",
     "governorate": "Alexandria", "governorate_ar": "الإسكندرية",
     "vat_id": "172-538-960", "commercial_registry_no": "871523",
     "website": "https://alex-industrial.example.com", "email": "info@alex-industrial.example.com",
     "phone": "+20 3 4310 887", "language": "ar"},
    # --- the importers: no Egyptian register, and duty and freight in their landed cost ---------
    {"name": "Gulf Reinforcement Trading", "name_ar": "الخليج لتجارة حديد التسليح",
     "legal_name": "Gulf Reinforcement Trading FZE", "country": "AE",
     "city": "Dubai", "city_ar": "دبي", "category": "STEEL", "score": 79,
     "address": "Jebel Ali Free Zone, Dubai",
     "website": "https://gulf-rebar.example.com", "email": "sales@gulf-rebar.example.com",
     "phone": "+971 4 881 3377", "language": "ar"},
    {"name": "Emirates Cable Trading", "name_ar": "الإمارات لتجارة الكابلات",
     "legal_name": "Emirates Cable Trading FZE", "country": "AE",
     "city": "Sharjah", "city_ar": "الشارقة", "category": "ELECTRICAL", "score": 77,
     "address": "SAIF Zone, Sharjah",
     "website": "https://emirates-cable.example.com", "email": "sales@emirates-cable.example.com",
     "phone": "+971 6 557 2244", "language": "en"},
    {"name": "Anatolia Bearings", "name_ar": "الأناضول للرولمان",
     "legal_name": "Anatolia Bearings A.S.", "country": "TR",
     "city": "Istanbul", "city_ar": "إستانبول", "category": "SPARE_PARTS", "score": 75,
     "address": "İkitelli OSB, Istanbul",
     "website": "https://anatolia-bearings.example.com", "email": "export@anatolia-bearings.example.com",
     "phone": "+90 212 549 7710", "language": "en"},
    {"name": "Jeddah Industrial Supply", "name_ar": "جدة للتوريدات الصناعية",
     "legal_name": "Jeddah Industrial Supply Co.", "country": "SA",
     "city": "Jeddah", "city_ar": "جدة", "category": "MRO", "score": 73,
     "address": "Industrial City 2, Jeddah",
     "website": "https://jeddah-industrial.example.com", "email": "sales@jeddah-industrial.example.com",
     "phone": "+966 12 608 4411", "language": "ar"},
]

#: What a client sees when they open a seeded supplier: the dataset is invented, and saying so is
#: cheaper than a client discovering it. Kept short so it reads as a note, not as a disclaimer page.
DEMO_DATA_NOTE = ("بيانات تجريبية: اسم الشركة والأرقام الضريبية والسجل التجاري والعنوان أرقام مُختلقة "
                  "للعرض فقط، وليست لشركة حقيقية. | Demo data: invented firm, tax registration, "
                  "commercial register and address - not a real company.")

DEMO_PLANTS = [
    {"code": "PLT-SADAT", "name": "Sadat City Plant", "name_ar": "مصنع مدينة السادات",
     "city": "Sadat City", "address": "المنطقة الصناعية الثانية، مدينة السادات، المنوفية"},
    {"code": "PLT-6OCT", "name": "6th of October Plant", "name_ar": "مصنع السادس من أكتوبر",
     "city": "6th of October", "address": "المنطقة الصناعية الرابعة، السادس من أكتوبر، الجيزة"},
    {"code": "PLT-ALEX", "name": "Alexandria Plant", "name_ar": "مصنع الإسكندرية",
     "city": "Alexandria", "address": "المنطقة الصناعية بالعامرية، الإسكندرية"},
]


COLUMN_SYNONYMS: dict[str, list[str]] = {
    "description": ["item", "description", "material", "product", "البيان", "الوصف", "الصنف", "الخامة", "المادة"],
    "quantity": ["quantity", "qty", "amount", "الكمية", "العدد", "الكميه"],
    "uom": ["unit", "uom", "unit of measure", "الوحدة", "وحده القياس", "الوحده"],
    "needed_by": ["required date", "required by", "needed by", "delivery date", "تاريخ التسليم", "تاريخ الاحتياج", "الموعد"],
    "plant": ["plant", "site", "location", "المصنع", "الموقع", "الفرع"],
    "spec": ["spec", "specification", "grade", "المواصفات", "الدرجة", "المقاس"],
    "target_price": ["target price", "budget", "price", "السعر المستهدف", "الميزانية", "السعر"],
    "currency": ["currency", "العملة"],
    "sku": ["sku", "code", "item code", "الكود", "كود الصنف"],
}
