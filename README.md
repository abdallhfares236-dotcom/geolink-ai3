# GeoLink AI

منظومة وكلاء ذكاء اصطناعي متعددة الأدوار مبنية بـ **Python** و**Streamlit** و**Google GenAI SDK (`google-genai`)**، ومهيأة للنشر عبر **GitHub** و**Render** دون الاعتماد على قواعد بيانات داخلية ضمن المستودع.

## البنية الأساسية للمشروع

* `app.py`: واجهة المستخدم في Streamlit، وتشمل اختيار دور الوكيل (`general`, `coder`, `researcher`, `ui_builder`, `tester`)، وعرض سجل المهارات المسجلة وتصفيتها حسب الدور، وتشغيل سير عمل الفريق (`run_team_workflow`)، وإدارة المحادثات والمهام طويلة الأمد.
* `agent_engine.py`: محرك الوكلاء (`GeoLinkAgentEngine`) المسؤول عن حلقات استدعاء الأدوات متعددة الدورات (`ask_with_trace`)، والتفويض إلى الوكلاء المتخصصين (`delegate_to_specialist`)، وتنسيق سير العمل الجماعي (`run_team_workflow`).
* `model_gateway.py`: بوابة الاتصال بالنماذج (`GeminiGateway`) وإدارة أوضاع العمل (`متكيف`، `تحليل أعمق`، `برمجة ومهام معقدة`، `تخطيط ومهام طويلة`) وميزانيات التفكير.
* `skill_registry.py`: سجل المهارات (`SkillRegistry`) وفحص الكود عبر `AST` وتقييم المصادر والرخص وربط المهارات بالأدوار المتخصصة.
* `task_and_chat_manager.py`: إدارة المحادثات والمهام طويلة الأمد عبر ملفات JSON خفيفة (`WorkspaceStore`) دون قاعدة بيانات داخلية.
* `tools.py`: موصلات فحص مخطط قاعدة البيانات (`inspect_database_schema`)، واستعلامات `SQL` للقراءة فقط (`query_sql_database`)، وقراءة ملفات `CSV` / `JSON` / `TXT` (`read_tabular_or_json_file`)، واستدعاء `REST API` (`call_rest_api`).
* `math_engine.py`: دوال الحسابات والإحصاء والتحليل الهندسي والجيوتقني (`describe_numeric_series`، `compute_slope_factor_of_safety`، `evaluate_linear_expression`).
* `requirements.txt`: حزم التشغيل المطلوبة (`google-genai`، `SQLAlchemy`، `streamlit`، `pandas`).
* `.gitignore`: استبعاد الملفات المؤقتة، وبيانات التشغيل (`workspace_data/`، `custom_skills/`)، والملفات الحساسة، وملفات قواعد البيانات (`*.db`، `*.sqlite`).
* `README.md`: مرجع التوثيق والتشغيل الموحد للمشروع.

## الأدوار المتخصصة وسير العمل

* **الأدوار المدعومة (`AGENT_ROLES`):** `general`، `coder`، `researcher`، `ui_builder`، `tester`.
* **سير عمل الفريق (`run_team_workflow`):** ينفّذ هدفاً عبر سلسلة من الأدوار المتخصصة بالتسلسل ويجمع المخرجات وسجل تنفيذ الأدوات (`trace`) في تقرير منظم.
* **سجل المهارات (`SkillRegistry`):** يتحقق من صحة الكود عبر `AST`، ويمنع الوحدات والدوال المحظورة، ويقيّم المصدر والرخصة، ويحمّل الدوال المعتمدة لكل دور تلقائياً.

## طبقة الأدوات المحكومة

توثيق سجل الأدوات وموجّهها ومحرك التنفيذ المحاكى افتراضياً وحدود الأمان: [`docs/tool-runtime.md`](docs/tool-runtime.md).

## طابور المهام المستدام

أُضيف أساس لطابور SQLite ذي سجلات دائمة، وعقود عمل (leases)، وإعادة المحاولة، ومنع تكرار إدراج المهمة: [`docs/task-queue.md`](docs/task-queue.md). ويمكن تهيئته اختيارياً عبر `GeoLinkOrchestrator` لإدراج المهام واستلامها بواسطة عامل خارجي.

## نظام العمال الموثوقين

أُضيف سجل للعمال الموثوقين وموزّع مهام يربط الطابور بتنفيذات ثابتة ومراجعة، دون تنفيذ أي كود وارد داخل حمولة المهمة: [docs/worker-runtime.md](docs/worker-runtime.md). هذه النسخة لا توفر عزلاً على مستوى نظام التشغيل؛ لذلك لا تسجّل كوداً مولداً من النماذج كمعالج عامل.

## إعداد البيئة والتشغيل

1. اضبط متغير البيئة `GEMINI_API_KEY` في بيئة التشغيل أو في إعدادات الخدمة على **Render**.
2. ثبّت الحزم المطلوبة:
   ```bash
   pip install -r requirements.txt
