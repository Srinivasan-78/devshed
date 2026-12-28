# Changelog

## [0.8.0](https://github.com/Srinivasan-78/devshed/compare/v0.7.2...v0.8.0) (2026-12-28)


### Features

* **self-healing:** run the whole tool on selfheal-rs, drop Python ([#238](https://github.com/Srinivasan-78/devshed/issues/238)) ([b545149](https://github.com/Srinivasan-78/devshed/commit/b5451490437c3054e64bcb1a6e22d86a2b0f1b3f))


### Bug Fixes

* close gaps from review of [#222](https://github.com/Srinivasan-78/devshed/issues/222)-[#224](https://github.com/Srinivasan-78/devshed/issues/224) ([#225](https://github.com/Srinivasan-78/devshed/issues/225)) ([cdd680a](https://github.com/Srinivasan-78/devshed/commit/cdd680a512c4da7d30dd7147a1d4ba5b1a2a7c58))
* production-readiness audit fixes ([#227](https://github.com/Srinivasan-78/devshed/issues/227)) ([171b74d](https://github.com/Srinivasan-78/devshed/commit/171b74da539bf794ae9056c43321690af5c929e8))

## [0.7.2](https://github.com/Srinivasan-78/devshed/compare/v0.7.1...v0.7.2) (2026-12-18)


### Bug Fixes

* **pdf,csp:** allow blob: in frame-src CSP and use native &lt;a download&gt; ([#215](https://github.com/Srinivasan-78/devshed/issues/215)) ([15a399e](https://github.com/Srinivasan-78/devshed/commit/15a399eb10ae83324dc24d6a8c441c6849f8610f))
* **perf,reliability:** harden Python/Rust backends and parity ([#223](https://github.com/Srinivasan-78/devshed/issues/223)) ([9bdc175](https://github.com/Srinivasan-78/devshed/commit/9bdc1755b1cb5fb751c46669865a256411d75b83))
* **ux-a11y:** fix contrast, CSS vars, standalone theme toggle, focus, touch targets, and non-blocking PDF dialog ([#224](https://github.com/Srinivasan-78/devshed/issues/224)) ([93a78c5](https://github.com/Srinivasan-78/devshed/commit/93a78c5bcf4702d93bb88cdbef3beb6046145a61))

## [0.7.1](https://github.com/Srinivasan-78/devshed/compare/v0.7.0...v0.7.1) (2026-12-17)


### Bug Fixes

* **backend:** harden null YAML with-blocks, CLI profile errors, nan/inf hours, and relpath fallback ([#213](https://github.com/Srinivasan-78/devshed/issues/213)) ([096d31e](https://github.com/Srinivasan-78/devshed/commit/096d31e7972311c8522de2fe46a6d204c54bd398))
* **frontend:** bulletproof PDF downloads, PDF.js worker fallback, dashboard listeners, and panel UX ([#208](https://github.com/Srinivasan-78/devshed/issues/208)) ([51dd410](https://github.com/Srinivasan-78/devshed/commit/51dd410a3b8481ebc5288cb03d7ab5dbd40812e8))
* **frontend:** resolve CodeQL alert [#9](https://github.com/Srinivasan-78/devshed/issues/9) and harden SVG/CDN/DOM handling ([#212](https://github.com/Srinivasan-78/devshed/issues/212)) ([9acacce](https://github.com/Srinivasan-78/devshed/commit/9acacce06add5b01e5f0218747093cedffca9101))
* harden Python and Rust backends from adversarial audit ([#209](https://github.com/Srinivasan-78/devshed/issues/209)) ([1443281](https://github.com/Srinivasan-78/devshed/commit/14432811b4f4052049bc58b9445f28375ffad43c))
* **infra:** harden edge worker SSRF/limits, CSP, CI checks, TF/Ansible, and bash scripts ([#210](https://github.com/Srinivasan-78/devshed/issues/210)) ([e7c689a](https://github.com/Srinivasan-78/devshed/commit/e7c689af6511dc80f6c0fa948829e3a282ce983f))
* **infra:** resolve CodeQL workflow alerts and IPv6 ULA SSRF host check ([#214](https://github.com/Srinivasan-78/devshed/issues/214)) ([98be186](https://github.com/Srinivasan-78/devshed/commit/98be18699d9f913f201ed3683f6554e5c4a73308))

## [0.7.0](https://github.com/Srinivasan-78/devshed/compare/v0.6.0...v0.7.0) (2026-12-17)


### Features

* **ci-cost:** parallel profiler, unpinned action detector, and browser auto-optimizer ([#198](https://github.com/Srinivasan-78/devshed/issues/198)) ([70ff1b6](https://github.com/Srinivasan-78/devshed/commit/70ff1b641852cdaf37815363a91f9f12cbe62249))
* **cicost,brainrot,minecraft:** add CO2 ROI badge, workflow DAG, retention/TTS, and PaperMC check ([#207](https://github.com/Srinivasan-78/devshed/issues/207)) ([1125090](https://github.com/Srinivasan-78/devshed/commit/1125090912b8e1643016d57fb09e272740ec1ec7))
* **edge,rust:** add Cloudflare Companion Worker, architecture analysis & Rust Dockerfiles ([#204](https://github.com/Srinivasan-78/devshed/issues/204)) ([ace792d](https://github.com/Srinivasan-78/devshed/commit/ace792dee514febf865d99b7a1401b405e67bd17))
* parallelize assemble.py, add pigz backup, and upgrade brainrot/minecraft panels ([#197](https://github.com/Srinivasan-78/devshed/issues/197)) ([34c1fbb](https://github.com/Srinivasan-78/devshed/commit/34c1fbb7b69c17c9d991fd66429fdbf0be066108))
* **pdf,doc2md:** add concurrent pools, PNG/image tools, URL import, and context meter ([#195](https://github.com/Srinivasan-78/devshed/issues/195)) ([f7e0394](https://github.com/Srinivasan-78/devshed/commit/f7e039471fe9b8ea0432c2c0746555bf29e200cb))
* **pdf,doc2md:** add tamper seal, PII auto-redactor, RAG JSONL chunker, URL import, and LLM cost meter ([#205](https://github.com/Srinivasan-78/devshed/issues/205)) ([2782c27](https://github.com/Srinivasan-78/devshed/commit/2782c27910cb96866ffb2c61821286713b34a6a5))
* **shell:** add toast stack, keyboard shortcuts, recent tools, and BroadcastChannel hub ([#200](https://github.com/Srinivasan-78/devshed/issues/200)) ([0ad59a9](https://github.com/Srinivasan-78/devshed/commit/0ad59a932686f95bd86959cab0ab475516bcb2d2))
* **sre-cloud:** add live health prober, SLO/DORA KPIs, blast-radius SVG, cloud-init, and carbon/egress guard ([#206](https://github.com/Srinivasan-78/devshed/issues/206)) ([f2a3747](https://github.com/Srinivasan-78/devshed/commit/f2a374711e90c75b4a102b32fc543baa375afdd8))
* **sre,multicloud:** add interactive chaos simulator and free-tier config generator ([#202](https://github.com/Srinivasan-78/devshed/issues/202)) ([6dacd70](https://github.com/Srinivasan-78/devshed/commit/6dacd70588a9b0b5c009ab7c0ed7e013609ed9fd))
* **sre,multicloud:** add Rust fast path, keep-alive healthcheck, sparkline UI, TF plugin cache, pricing TTL cache, bulk teardown, and quota/SSH UI ([#196](https://github.com/Srinivasan-78/devshed/issues/196)) ([d53e4b7](https://github.com/Srinivasan-78/devshed/commit/d53e4b7cd3361d0a5d3cb3916dc7d6c0ad00aadd))
* upgrade PDF Tools (signature pad, metadata scrubber) and Doc2MD (token bars, XML copy, safe preview) ([#201](https://github.com/Srinivasan-78/devshed/issues/201)) ([95a97ae](https://github.com/Srinivasan-78/devshed/commit/95a97ae9d0abd53f0283d90111672bc67d9b5413))
* upgrade Tool 05, Tool 06, and Tool 07 with annualized ROI, karaoke preview, and MC toggles ([#203](https://github.com/Srinivasan-78/devshed/issues/203)) ([3685102](https://github.com/Srinivasan-78/devshed/commit/368510245cd8083cd0999fbb2b5584e7e3d34221))

## [0.6.0](https://github.com/Srinivasan-78/devshed/compare/v0.5.2...v0.6.0) (2026-12-17)


### Features

* **brainrot:** add local file input and caption style presets ([#191](https://github.com/Srinivasan-78/devshed/issues/191)) ([0c9e4c8](https://github.com/Srinivasan-78/devshed/commit/0c9e4c8afa6a706fa6120972fba7f8cd3100c858))
* **ci-cost:** add CI Cost Profiler & Auto-Optimizer as 7th DevShed tool ([#183](https://github.com/Srinivasan-78/devshed/issues/183)) ([30dba35](https://github.com/Srinivasan-78/devshed/commit/30dba3521859099b1be2f57a550e50699eaa3821))
* **ci-cost:** add matrix waste detection, open-pr CLI, and live GitHub repo scanner ([#187](https://github.com/Srinivasan-78/devshed/issues/187)) ([665d3bf](https://github.com/Srinivasan-78/devshed/commit/665d3bf1aab42ef746959b1de07ba5a9e9338022))
* **doc2md:** add llms.txt bundle generator with token budget ([#186](https://github.com/Srinivasan-78/devshed/issues/186)) ([752d732](https://github.com/Srinivasan-78/devshed/commit/752d732990d4c8c2d983549dc54a48684c46ed32))
* **minecraft:** add backup archive verification and server.properties validator ([#190](https://github.com/Srinivasan-78/devshed/issues/190)) ([554b9ef](https://github.com/Srinivasan-78/devshed/commit/554b9ef2b952aba811016e704b9f6ab5483a187c))
* **multicloud:** add resource TTL auto-expiry and complete Azure/Oracle Terraform modules ([#189](https://github.com/Srinivasan-78/devshed/issues/189)) ([7cba038](https://github.com/Srinivasan-78/devshed/commit/7cba038a45994e560dee85acb513803b4a915122))
* **pdf-tools:** add client-side watermark, redaction box, and Doc2MD handoff ([#188](https://github.com/Srinivasan-78/devshed/issues/188)) ([4dbd6cf](https://github.com/Srinivasan-78/devshed/commit/4dbd6cf832c9b781b4604d8865c42712bdb0bbde))
* **rust:** add Cargo workspace with Rust CLIs for ci-cost, doc2md, selfheal, and mc-gitops ([#193](https://github.com/Srinivasan-78/devshed/issues/193)) ([aaab905](https://github.com/Srinivasan-78/devshed/commit/aaab9050ab98f7134ce471e106dafde61e237f72))
* **self-healing:** add live log fetch, SRE metrics KPIs, and rich alert payload ([#185](https://github.com/Srinivasan-78/devshed/issues/185)) ([8bef2f5](https://github.com/Srinivasan-78/devshed/commit/8bef2f5216e44f0fc151f49df156932379685da9))
* **site:** add Ctrl+K command palette and workspace navigation ([#192](https://github.com/Srinivasan-78/devshed/issues/192)) ([f6aafee](https://github.com/Srinivasan-78/devshed/commit/f6aafeeb6db65ba0b22adb6a8f19611fb7dfe4dc))

## [0.5.2](https://github.com/Srinivasan-78/devshed/compare/v0.5.1...v0.5.2) (2026-12-16)


### Bug Fixes

* **brainrot:** improve API retries, async ffprobe, atomic audio, and test coverage ([#167](https://github.com/Srinivasan-78/devshed/issues/167)) ([f1dae10](https://github.com/Srinivasan-78/devshed/commit/f1dae10ee8ba5cd85681a7adc6403a2454427b69))
* **ci:** harden workflows, ssh-setup, and repo configs ([#166](https://github.com/Srinivasan-78/devshed/issues/166)) ([9546721](https://github.com/Srinivasan-78/devshed/commit/9546721773e1c7962ee146b9f21279eb71a4baea))
* **doc2md:** harden converter, action inputs, web UI, and tests ([#171](https://github.com/Srinivasan-78/devshed/issues/171)) ([40d356c](https://github.com/Srinivasan-78/devshed/commit/40d356cb7688d8ced31801862031d126df069ed6))
* **minecraft:** harden backup, update checksums, systemd unit, and shell scripts ([#165](https://github.com/Srinivasan-78/devshed/issues/165)) ([6be374f](https://github.com/Srinivasan-78/devshed/commit/6be374f412612fc4184d02b20edf5b5b47f8ec86))
* **multicloud:** harden terraform, ansible, api security, accessibility, and tests ([#175](https://github.com/Srinivasan-78/devshed/issues/175)) ([53b7e48](https://github.com/Srinivasan-78/devshed/commit/53b7e48f8d0a1f878802859d5c8e3dd5fc960b48))
* **pdf-tools:** harden API validation, editor UX, accessibility, and tests ([#172](https://github.com/Srinivasan-78/devshed/issues/172)) ([f2c010c](https://github.com/Srinivasan-78/devshed/commit/f2c010cbe17614ca7e834192cfeeaba542db40f8))
* **self-healing:** harden app, scripts, dashboard, ansible, and tests ([#170](https://github.com/Srinivasan-78/devshed/issues/170)) ([be0cc43](https://github.com/Srinivasan-78/devshed/commit/be0cc436debb9449dd78e55f744ce0e58b190783))
* **site:** improve accessibility, security headers, and theme handling ([#180](https://github.com/Srinivasan-78/devshed/issues/180)) ([89c7680](https://github.com/Srinivasan-78/devshed/commit/89c7680090cb55dd20eeac797b81ceeb579ddea5))

## [0.5.1](https://github.com/Srinivasan-78/devshed/compare/v0.5.0...v0.5.1) (2026-12-16)


### Bug Fixes

* **study-video:** repair the Generate Study Video workflow ([#45](https://github.com/Srinivasan-78/devshed/issues/45)) ([807c95d](https://github.com/Srinivasan-78/devshed/commit/807c95d7e25ad0fb55c74c4e2cbc7a911df0f5d9))

## [0.5.0](https://github.com/Srinivasan-78/devshed/compare/v0.4.0...v0.5.0) (2026-12-16)


### Features

* **site:** share image, description and canonical link for the launcher ([#42](https://github.com/Srinivasan-78/devshed/issues/42)) ([e15ab26](https://github.com/Srinivasan-78/devshed/commit/e15ab2612d97bda0cc516a6f0a9599fde8466519))

## [0.4.0](https://github.com/Srinivasan-78/devshed/compare/v0.3.0...v0.4.0) (2026-12-16)


### Features

* **site:** allow Cloudflare Web Analytics and bot detection in the CSP ([#39](https://github.com/Srinivasan-78/devshed/issues/39)) ([e9c1b70](https://github.com/Srinivasan-78/devshed/commit/e9c1b7034fe9c13687d651f3ce3251cb67a31f04))

## [0.3.0](https://github.com/Srinivasan-78/devshed/compare/v0.2.0...v0.3.0) (2026-12-16)


### Features

* **site:** send the main site's security headers from Cloudflare Pages ([#37](https://github.com/Srinivasan-78/devshed/issues/37)) ([5b70975](https://github.com/Srinivasan-78/devshed/commit/5b709756f6269573f006fa1bbf7344ad1ac89248))

## [0.2.0](https://github.com/Srinivasan-78/devshed/compare/v0.1.0...v0.2.0) (2026-12-16)


### Features

* add multicloud, brainrot, and minecraft workbenches to DevShed ([6ace78c](https://github.com/Srinivasan-78/devshed/commit/6ace78c2857377db2ed615d9eba6ba433aafe6de))
* **pdf:** align PDF tool cards and dropzone with DevShed design system ([26e03c4](https://github.com/Srinivasan-78/devshed/commit/26e03c4272b8448ceb779e5add807fece30708b2))
* unify DevShed shell, tools, and workbenches under shared design system ([4986927](https://github.com/Srinivasan-78/devshed/commit/49869271e5de99d0e876076f298b6ba50b6d3c2b))


### Bug Fixes

* add the missing .env.example, correct setup docs, gate unbuilt providers ([b852812](https://github.com/Srinivasan-78/devshed/commit/b8528126649e579ce3a45727c9c181cbfdcdb301))
* **ci:** .authormark.json ([25530a2](https://github.com/Srinivasan-78/devshed/commit/25530a267a322453430ce4be90030898b75034d3))
* **ci:** .authormark.json ([af5fcb2](https://github.com/Srinivasan-78/devshed/commit/af5fcb280eaee356a4c565355a98d4a2071010b4))
* **ci:** .authormark.json ([1e79583](https://github.com/Srinivasan-78/devshed/commit/1e79583c75e2259bb3b6f2cc235b8c4ab6e6709f))
* **ci:** .authormark.json ([17b6ef0](https://github.com/Srinivasan-78/devshed/commit/17b6ef05584c8f385bcc99fb3fea04f3caaabe92))
* **ci:** .authormark.json ([203e8e3](https://github.com/Srinivasan-78/devshed/commit/203e8e3ce407a2dcdad7f1555383e9b4e013416f))
* **ci:** .authormark.json ([#17](https://github.com/Srinivasan-78/devshed/issues/17)) ([79095f7](https://github.com/Srinivasan-78/devshed/commit/79095f71fae0be2ed92d865536babe59d0c3d92b))
* **ci:** align fastapi version across subprojects ([22aeb15](https://github.com/Srinivasan-78/devshed/commit/22aeb153d746235c180aff7af250d5f223bd18cc))
* **ci:** make Backup World SSH fail fast instead of hanging to job timeout ([7151ec0](https://github.com/Srinivasan-78/devshed/commit/7151ec0e5902682d81b0cb458851adfbd8357097))
* **ci:** make SSH fail fast instead of hanging to the job timeout ([a82143c](https://github.com/Srinivasan-78/devshed/commit/a82143c94a1bcaa04757383e173df39bdbd3153a))
* **ci:** pin ruff/ansible-lint via --spec so pipx run resolves the version ([c4c1ff6](https://github.com/Srinivasan-78/devshed/commit/c4c1ff65da282fd049c0ddd03867773e173e2cd5))
* **ci:** pin ruff/ansible-lint via --spec so pipx run resolves the version ([6a5f3dd](https://github.com/Srinivasan-78/devshed/commit/6a5f3ddd7ee29f64651e7ed62fdc7e5ba17b98aa))
* **ci:** quote input description containing a colon (made backup.yml unparseable) ([08193f1](https://github.com/Srinivasan-78/devshed/commit/08193f106d7755a9e60434e1cd91e8459a3fe870))
* **ci:** stamp missing authorship watermarks ([8e5e7e8](https://github.com/Srinivasan-78/devshed/commit/8e5e7e87c7ae98168e0482adaeb34d5fa1fbaa69))
* **ci:** stamp missing authorship watermarks ([7bd2088](https://github.com/Srinivasan-78/devshed/commit/7bd20885add8db1e355ff3d011f43e5d457585ef))
* **ci:** unbreak authormark + reuse checks ([4985e16](https://github.com/Srinivasan-78/devshed/commit/4985e16abb685baa9daebb369f7aad00ba4bac03))
* **ci:** unbreak authormark + reuse checks ([b03e04e](https://github.com/Srinivasan-78/devshed/commit/b03e04e626d1b682ebad6b715273a5cf36529237))
* **ci:** unbreak authormark + reuse checks ([abc4ff8](https://github.com/Srinivasan-78/devshed/commit/abc4ff85e8a1f9c88a2f9088aedfdd431b1dacbf))
* **ci:** unbreak authormark + reuse checks ([a7c0026](https://github.com/Srinivasan-78/devshed/commit/a7c0026dcd92e222b50b7290dfe9a59fefbe41a6))
* **ci:** unbreak authormark + reuse checks ([b488284](https://github.com/Srinivasan-78/devshed/commit/b488284562e4ad60de560da851741082cd391b2f))
* defer app.js execution and guard library initialization to prevent blank home screen ([#14](https://github.com/Srinivasan-78/devshed/issues/14)) ([d4ba879](https://github.com/Srinivasan-78/devshed/commit/d4ba8790d0e0d3a113e4903b3ea797c76961f2dd))
* escape filenames, add SRI, validate backend input ([93b646e](https://github.com/Srinivasan-78/devshed/commit/93b646ec248dc4919b43e46620d6ecb441557850))
* repair rollback path, harden pipeline, rewrite README ([b2355ff](https://github.com/Srinivasan-78/devshed/commit/b2355ff96726baed9fd53656ba3ac0a25c3653a6))
* repo-wide review fixes across all six tools ([671d000](https://github.com/Srinivasan-78/devshed/commit/671d00077f6643f72cd7683daa559c47dcc7fb46))
* resolve CI, security, monorepo, UI, and documentation gaps ([44cd69a](https://github.com/Srinivasan-78/devshed/commit/44cd69a956b89b02e9d71cf582a6f0664d5986f3))
* resolve Lighthouse accessibility landmarks, file input label, and SEO metadata ([240c5af](https://github.com/Srinivasan-78/devshed/commit/240c5afdbdcd97d46fb21304c9094033fd93efdd))
* resolve Lighthouse accessibility landmarks, file input label, and SEO metadata ([89e4f3b](https://github.com/Srinivasan-78/devshed/commit/89e4f3bfed64475ee18c1f17968c43d477b004f2))
* resolve Lighthouse findings (viewport, SEO, a11y contrast, render-blocking scripts) ([bba9d41](https://github.com/Srinivasan-78/devshed/commit/bba9d41dc57273795562e72f76450040a826d032))
* resolve Lighthouse findings for viewport, meta description, render-blocking scripts, and contrast ([1c73735](https://github.com/Srinivasan-78/devshed/commit/1c737358582d2b53bbf3d48dbdada3ed9af244c1))
* resolve PDF rotate preview, stale doc2md links, workbench CLI/configs, favicons, and add root CI ([92ee0cf](https://github.com/Srinivasan-78/devshed/commit/92ee0cf622f30eaf5630b8e92598005507694319))
* resolve remaining review findings across all six tools ([5cc5451](https://github.com/Srinivasan-78/devshed/commit/5cc54513f1403ad8f06ee5321a6dff4c5b17afa9))
* **security:** resolve 3 CodeQL alerts and bump Pillow to 13.0.0 ([#8](https://github.com/Srinivasan-78/devshed/issues/8)) ([45b7e42](https://github.com/Srinivasan-78/devshed/commit/45b7e42adfeb3f5b43a74d504bc989989c5eec5c))
* validate background_group before spending the run, add permissions ([41d1d4c](https://github.com/Srinivasan-78/devshed/commit/41d1d4c1e71ec0f64b13cc75b8881153f7cc8822))


### Performance Improvements

* eliminate render-blocking fonts and defer heavy library scripts ([e8e7f08](https://github.com/Srinivasan-78/devshed/commit/e8e7f0891fd11672a2dee67f6bb63b71cdf95d03))
* eliminate render-blocking fonts and defer heavy library scripts ([00f2003](https://github.com/Srinivasan-78/devshed/commit/00f2003279e87dadfcd653cbdde52244c8f9ebd5))
