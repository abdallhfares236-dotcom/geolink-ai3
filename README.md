# GeoLink AI

منظومة وكلاء ذكاء اصطناعي متعددة الأدوار مبنية بـ **Python** و**Streamlit** و**Google GenAI SDK (`google-genai`)**، ومهيأة للنشر عبر **GitHub** و**Docker Compose**، وتستخدم SQLite للتخزين المحلي الدائم مع وحدات تخزين قابلة للاستمرار.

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

## الذاكرة المؤسسية الدائمة

تستخدم `GeoLinkMemoryStore` قاعدة SQLite افتراضياً في `data/platform_memory.sqlite3`، مع وضع WAL ومعاملات كتابة وإصدارات تفاؤلية تمنع الكتابة فوق لقطة أحدث بصمت. عند وجود ملف الذاكرة JSON القديم، تتم هجرته مرة واحدة إلى SQLite مع إبقاء الملف الأصلي دون حذف. تُرفض الملفات التالفة بدلاً من استبدالها بذاكرة فارغة.

يمكن تغيير المسار عبر `GEOLINK_MEMORY_DB`. وفي Docker Compose يُحفظ الملف داخل وحدة `geolink_data` المشتركة بين التطبيق والعامل. تظل واجهة JSON متاحة للتوافق والاختبارات عند تمرير `local_path` صراحةً.

المزامنة إلى GitHub والقراءة من الحالة البعيدة أصبحتا خيارين صريحين؛ الحفظ المحلي لا ينشئ commits تلقائياً. راجع [docs/memory-store.md](docs/memory-store.md).

### تنسيق العمال وفرق الوكلاء

تستخدم طوابير المهام رموز fencing فريدة لكل مطالبة؛ لا يستطيع عامل انتهى عقده أن يمدد أو يكمل أو يفشل مطالبة أحدث حتى لو أعاد استخدام معرّف العامل نفسه. يتلقى العامل إشارة `lease_lost` ويجب أن يتعاون مع الإلغاء قبل الآثار الخارجية. هذه الطبقة ما زالت SQLite على مضيف واحد؛ التوسع متعدد الخوادم يتطلب backend مشتركاً مثل PostgreSQL. التفاصيل في [docs/worker-coordination.md](docs/worker-coordination.md).

## التطور السحابي المحكوم

يحتوي `.github/workflows/cloud-evolution.yml` على تشغيل مجدول بوضع لا يستدعي النماذج، وتشغيل يدوي لا يسمح باستدعاءات النماذج الخارجية إلا بعد تفعيل الخيار صراحةً. تحفظ التقارير ولقطات SQLite كـ artifacts لمدة 30 يوماً وتستعيد أحدث لقطة عند التشغيل التالي. هذا جسر استمرارية مناسب لتجارب GitHub Actions، وليس بديلاً عن قاعدة بيانات مُدارة أو قرص دائم في بيئة الإنتاج.

## طابور المهام المستدام

أُضيف أساس لطابور SQLite ذي سجلات دائمة، وعقود عمل (leases)، وإعادة المحاولة، ومنع تكرار إدراج المهمة: [`docs/task-queue.md`](docs/task-queue.md). ويمكن تهيئته اختيارياً عبر `GeoLinkOrchestrator` لإدراج المهام واستلامها بواسطة عامل خارجي.

## نظام العمال الموثوقين

أُضيف سجل للعمال الموثوقين وموزّع مهام يربط الطابور بتنفيذات ثابتة ومراجعة، دون تنفيذ أي كود وارد داخل حمولة المهمة: [docs/worker-runtime.md](docs/worker-runtime.md). هذه النسخة لا توفر عزلاً على مستوى نظام التشغيل؛ لذلك لا تسجّل كوداً مولداً من النماذج كمعالج عامل.

## مدير فرق الوكلاء

أُضيف مدير فرق يربط الفرق بعمال مسجلين فعلياً، ويتحقق من عضوية العمال ومسارات المهام واعتماديات الخطة، ولا يطلق إلا الخطوات الجاهزة مع مفاتيح منع التكرار: [docs/agent-team-manager.md](docs/agent-team-manager.md). هذه طبقة تنسيق للعمال الموثوقين وليست بعدُ نظام وكلاء نماذج مستقلين.

## منسق تشغيل الفرق الدائم

أُضيف `team_run_coordinator.py` لحفظ خطط الفرق وربط كل خطوة بمعرّف مهمة فعلي في SQLite، والتحقق من حالة المهمة قبل فتح الاعتماديات. لا تُعد الخطوة مكتملة إلا إذا أكد الطابور ذلك: [docs/team-run-coordinator.md](docs/team-run-coordinator.md).

## خدمة العمال الخلفية المستمرة

أُضيف `worker_service.py` لتشغيل عامل مستمر يستطلع الطابور، وينفذ المهام المسجلة، وينتظر عند الخمول، ويتوقف بأمان. يمكن تشغيل عامل النموذج الافتراضي عبر `python -m worker_service`، ويستخدم وضع `mock` دون تكلفة افتراضيًا. يتطلب التشغيل الفعلي مضيفًا دائمًا وقرصًا مستمرًا مشتركًا محليًا مع التطبيق؛ لا يقوم الكود بإنشاء استضافة سحابية تلقائيًا. راجع [docs/worker-service.md](docs/worker-service.md).


## تشغيل نموذج محلي عبر Ollama

أُضيف `ollama_gateway.py` كموصل اختياري إلى خادم Ollama على الجهاز نفسه (`127.0.0.1:11434`) دون مفتاح API أو اتصال بمزود سحابي. يتطلب تثبيت Ollama وتنزيل نموذج محلي وتوفر موارد الجهاز؛ لا يقوم GeoLink بتنزيل النماذج تلقائياً. يرفض الموصل عناوين الشبكة الخارجية ويستخدم HTTP loopback فقط. كما يستطيع فحص `/api/tags` للقراءة فقط لمعرفة النماذج المثبتة.

## فحص الموارد المحلية

أُضيف `local_runtime_manager.py` لإعداد تقرير قراءة فقط عن عدد المعالجات والذاكرة ومساحة القرص، وحالة Ollama والنماذج المحلية عند تهيئته. لا يثبت برامج أو ينزّل نماذج أو يشغّل خدمات، وتبقى المقاييس غير المتاحة `null`: [docs/local-runtime-inspection.md](docs/local-runtime-inspection.md).

## سجل استخدام النماذج والتكلفة

أُضيف `usage_ledger.py` لتسجيل استهلاك الرموز وزمن الاستجابة ومصدر التوليد (محاكاة أو مزود حي) بصورة دائمة، مع منع تخمين الأسعار أو تخزين المطالبات والأسرار. التكلفة تبقى مجهولة حتى ربط كتالوج أسعار موثوق: [docs/usage-ledger.md](docs/usage-ledger.md).

## عقد مهام الذكاء الاصطناعي الموحد

أُضيف `ai_task_protocol.py` لتعريف والتحقق من عقود طلب المهمة ونتيجتها بصورة مستقلة عن مزود النموذج، مع حدود للمدخلات والبيانات الوصفية ورفض حقول الأسرار. هذا العقد لا يغيّر واجهات البوابة أو الطابور أو العمال الحالية بعد؛ راجع [docs/ai-task-protocol.md](docs/ai-task-protocol.md) لمعمارية التكامل وحدود الإصدار الأول.

## ربط مهام النماذج بالعمال

أُضيف `model_task_adapter.py` لربط `TaskRequest` ببوابة `ModelGateway` الموجودة عبر معالج عامل موثوق، مع توحيد النتيجة في `TaskResult` وتطبيق فحص الموعد النهائي ورفض المهام ذات الميزانية حتى تتوفر آلية فعلية لفرض سقف الإنفاق. راجع [docs/model-task-adapter.md](docs/model-task-adapter.md). التكامل لا ينفذ كوداً مولداً ولا ينشئ بيئة عزل أو طابوراً موزعاً.

## التخطيط المستمر والطابور متعدد الخوادم

أُضيف `continuous_planning.py` لتسجيل الأهداف وإصدارات الخطط والاعتماديات وسجل القرارات، وتوزيع الخطوات الجاهزة على فريق مسجل بحد توازٍ، ثم متابعة حالة الطابور وإعادة التخطيط بعد الفشل مع الاحتفاظ بالخطوات المكتملة المثبتة. كما يضيف `model_plan_builder.py` محولاً صارماً لخطة JSON مقترحة من نموذج، و`planning_service.py` حلقة تشغيل مستمرة تعيد تقييم الأهداف على دورات محدودة مع إيقاف آمن، مع بقاء التحقق النهائي من مسارات العمال والصلاحيات لدى المؤسسة. ويمكن تسجيل عمال اختصاصيين إضافيين عبر `build_default_service(additional_workers=...)`، كما يوفر `create_model_worker_handler(...)` إنشاء معالج نموذج يطابق المزود الافتراضي المحدد في تعريف العامل. يجب تمرير handlers موثوقة ومهيأة بموافقات وميزانيات مناسبة عند استخدام مزودات مدفوعة. كما أُضيف `queue_backend.py` كعقد قابل للاستبدال و`postgres_task_queue.py` كتنفيذ PostgreSQL متعدد العمال باستخدام `SKIP LOCKED` ومفاتيح منع التكرار وملكية المهام ذات fencing tokens. تبقى SQLite خياراً محلياً لمضيف واحد فقط. يمكن اختيار PostgreSQL عبر `GEOLINK_QUEUE_BACKEND=postgresql` و`GEOLINK_DATABASE_URL`. راجع [docs/continuous-planning-and-postgres-queue.md](docs/continuous-planning-and-postgres-queue.md).

كما يدعم مسار مهام النماذج الآن محلل موافقات موثوق لكل مهمة، إلى جانب الموافقة الثابتة المتوافقة مع الإصدارات السابقة. يربط ذلك اختيار المزود بقائمة السماح وموافقة المهمة، ويمكن تمرير المحلل نفسه إلى حاجز الميزانية للحصول على حجز وتسوية لكل مهمة. أُضيف `postgres_budget_ledger.py` و`budget_ledger_backend.py` لتطبيق دفتر ميزانية مشترك بين العمال على PostgreSQL، بدلاً من دفاتر SQLite مستقلة لا تضمن سقف إنفاق موحداً عبر الخوادم. يجب أن تكون خدمات الموافقات وعروض الأسعار والتسوية موثوقة ومحقونة من التطبيق، ولا تُقبل الموافقات من payload المهمة.

## إعداد البيئة والتشغيل

1. اضبط متغير البيئة `GEMINI_API_KEY` في بيئة التشغيل أو في إعدادات الخدمة على **Render**.
2. ثبّت الحزم المطلوبة:
   ```bash
   pip install -r requirements.txt

## تكامل النماذج والأدوات متعدد البروتوكولات

أُضيف `tool_interop.py` لتحويل تعريفات الأدوات المراجعة إلى صيغ OpenAI Responses وChat Completions وGemini، وتوحيد طلبات استدعاء الأدوات ثم إرجاع نتائجها بصيغة المزود الأصلي. جميع الطلبات تمر عبر `ToolExecutionEngine` ولا يستطيع النموذج استدعاء أداة غير مسجلة أو تجاوز RBAC والموافقات والتدقيق. هذا محول محلي لعقود الأدوات وليس بعدُ اتصال MCP بعيداً أو نقل A2A؛ التفاصيل والحدود والمراحل التالية في [docs/model-tool-interoperability.md](docs/model-tool-interoperability.md).


## MCP / A2A / model routing and agent review

The interoperability foundation now includes `live_model_adapter.py` for explicitly authorized Gemini and OpenAI-compatible tool-calling (OpenAI, Groq, DeepSeek), plus loopback-only Ollama; `provider_health_service.py` performs bounded credential-safe live probes and feeds the route gate. `a2a_client.py` supports authenticated task submission, polling updates and cancellation. `durable_consensus.py` schedules proposer/reviewer/verifier opinions through registered workers and the durable queue. `postgres_tool_execution_store.py` provides shared PostgreSQL idempotency reservations and redacted audit records, integrated through `ToolExecutionEngine`. These integrations require caller-supplied provider credentials, explicit allowlists and a PostgreSQL service; they do not imply credentials or live external access are configured in this repository. See [docs/live-provider-a2a-and-durable-execution.md](docs/live-provider-a2a-and-durable-execution.md).
