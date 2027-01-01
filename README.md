# GeoLink AI

منظومة وكلاء ذكاء اصطناعي متعددة الأدوار مبنية بـ **Python** و**Streamlit** و**Google GenAI SDK (`google-genai`)**، ومهيأة للنشر عبر **GitHub** و**Docker Compose**، وتستخدم SQLite للتخزين المحلي الدائم مع وحدات تخزين قابلة للاستمرار.

## البنية الأساسية للمشروع

* `app.py`: واجهة المستخدم في Streamlit، وتشمل اختيار دور الوكيل (`general`, `coder`, `researcher`, `ui_builder`, `tester`)، وعرض سجل المهارات المسجلة وتصفيتها حسب الدور، وتشغيل سير عمل الفريق (`run_team_workflow`)، وإدارة المحادثات والمهام طويلة الأمد.
* `agent_engine.py`: محرك الوكلاء (`GeoLinkAgentEngine`) المسؤول عن حلقات استدعاء الأدوات متعددة الدورات (`ask_with_trace`)، والتفويض إلى الوكلاء المتخصصين (`delegate_to_specialist`)، وتنسيق سير العمل الجماعي (`run_team_workflow`).
* `model_gateway.py`: بوابة الاتصال بالنماذج (`GeminiGateway`) وإدارة أوضاع العمل (`متكيف`، `تحليل أعمق`، `برمجة ومهام معقدة`، `تخطيط ومهام طويلة`) وميزانيات التفكير.
* `skill_registry.py`: سجل المهارات (`SkillRegistry`) وفحص الكود عبر `AST` وتقييم المصادر والرخص وربط المهارات بالأدوار المتخصصة.
* `task_and_chat_manager.py`: إدارة المحادثات والمهام طويلة الأمد عبر ملفات JSON خفيفة (`WorkspaceStore`) دون قاعدة بيانات داخلية.
* `database_connection_registry.py`: موصلات قواعد البيانات المسجلة خادمياً عبر `connection_id` فقط، مع allowlists للمضيفين/المسارات، وحماية DNS، واتصالات PostgreSQL/SQLite للقراءة فقط؛ لا تقبل عناوين قواعد البيانات من النموذج.
* `tools.py`: اكتشاف معرّفات الاتصالات الآمنة وفحص المخطط والاستعلام عبر معرّفات الاتصال المعتمدة، وقراءة ملفات `CSV` / `JSON` / `TXT`، واستدعاء `REST API`.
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

## إعداد البيئة والتشغيل

1. اضبط متغير البيئة `GEMINI_API_KEY` في بيئة التشغيل أو في إعدادات الخدمة على **Render**.
2. ثبّت الحزم المطلوبة:
   ```bash
   pip install -r requirements.txt
   ```

## Evidence-based agent learning and controlled evolution

`agent_evaluation.py` introduces a deterministic evidence ledger, Beta(2,2) posterior reliability estimate, and a 95% Wilson lower confidence bound. Mock drills and unverified outcomes are explicitly excluded from capability confidence. Upgrade proposals require repeated verified non-mock evidence and at least one passing unit/integration test; proposal submission never marks tests as passed or grants automatic approval. The PostgreSQL ledger is append-only, idempotent, and selected only when `GEOLINK_AGENT_EVALUATION_DATABASE_URL` is explicitly configured; otherwise the runtime remains in-memory. See [docs/evidence-based-agent-evaluation.md](docs/evidence-based-agent-evaluation.md) and [docs/portable-agent-skills.md](docs/portable-agent-skills.md).

## Portable Agent Skills

`agent_skill_spec.py` validates the open Agent Skills `SKILL.md` format, supports metadata-only discovery and on-demand instruction loading, and keeps skill-declared tools separate from server-side authorization. See [docs/portable-agent-skills.md](docs/portable-agent-skills.md).



## Institutional architecture blueprint

The institutional strategy and architecture are maintained separately from runtime implementation:

- [Institutional Master Blueprint](docs/institution/MASTER_BLUEPRINT.md)
- [Architecture and GeoLink Integration Map](docs/institution/ARCHITECTURE.md)
- [Institutional Roadmap](docs/institution/ROADMAP.md)
- [Governance and Assurance](docs/institution/GOVERNANCE.md)
- [Architecture Decision Log](docs/institution/DECISION_LOG.md)
- Machine-readable registries: [sectors](institution/architecture/sectors.yaml), [systems](institution/architecture/systems.yaml), [layers](institution/architecture/layers.yaml), [dependencies](institution/architecture/dependencies.yaml), [capability states](institution/architecture/capability_states.yaml), and [capability inventory](institution/architecture/capabilities.yaml).

This blueprint is a strategic reference. The current capability inventory marks all 20 systems as designed; it does not claim that every listed capability is implemented, tested, verified, or continuously operational.

## Durable agent evaluation evidence

`postgres_agent_evaluation.py` provides an append-only PostgreSQL evidence ledger with idempotent inserts and mutation-blocking triggers. The Streamlit runtime uses it only when `GEOLINK_AGENT_EVALUATION_DATABASE_URL` is explicitly configured; otherwise it stays in-memory. See [docs/evidence-based-agent-evaluation.md](docs/evidence-based-agent-evaluation.md).


- [Institutional Integration Contract](docs/institution/INTEGRATION_CONTRACT.md)


## Governed workforce runtime readiness

`workforce_runtime_gate.py` composes trusted worker registration, verified non-mock evaluation, workforce lifecycle staging approval, live worker-presence leases, and an exact task-scoped approval verifier. It produces a fail-closed readiness assessment only; it does not claim tasks, call providers, or activate workers. See [docs/workforce-runtime-readiness.md](docs/workforce-runtime-readiness.md).


Round 6 workforce readiness now includes PostgreSQL adapters for worker presence, proposal lifecycle verification and exact task approvals, plus an append-only PostgreSQL evaluation ledger. See [docs/workforce-runtime-readiness.md](docs/workforce-runtime-readiness.md) and apply the operator migration only through an authorized schema-owner process.
