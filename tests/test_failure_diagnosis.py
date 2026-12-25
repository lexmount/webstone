import hashlib,json,unittest
from copy import deepcopy
from harness.web_fetch.failure_diagnosis import diagnose
from lexbench_webfetch.scoring import score_attempt
from lexbench_webfetch.response_input import apply_request_status
from lexbench_webfetch.metrics import evaluate_content
from lexbench_webfetch.stable_tasks import evaluate_stable_task
from harness.web_fetch.report_model import RenderContext

class FailureDiagnosisTests(unittest.TestCase):
 def record(self,**fields):return {'provider':'test','ok':False,'status_code':502,'metrics':{},'provider_metadata':{},**fields}
 def test_explicit_address_guard_is_not_an_origin_http_denial(self):
  row=self.record(status_code=403,error_type='api_error',error_message='HTTP 403')
  native=json.dumps({'success':False,'code':'BLOCKED_TARGET','error':'example.test does not resolve to an address the service may reach'})
  result=diagnose(row,{},'',native_raw=native)
  self.assertEqual(result['category'],'方法安全限制')
  self.assertIn('does not resolve',result['evidence'])
  ordinary=json.dumps({'error':{'upstream_status_code':403,'message':'unexpected status code: 403'}})
  self.assertEqual(diagnose(row,{},'',native_raw=ordinary)['category'],'源站拒绝该次访问')
 def test_native_certificate_failure_is_a_connection_error(self):
  native=json.dumps({'success':False,'code':'FETCH_FAILED','error':'invalid peer certificate: NotValidForName'})
  result=diagnose(self.record(error_type='api_error',provider_metadata={'api_http_status':502}),{},'',native_raw=native)
  self.assertEqual(result['category'],'取页连接失败')
  self.assertIn('NotValidForName',result['evidence'])
 def test_repeated_headings_do_not_stall_or_hide_article_content(self):
  from harness.web_fetch.failure_diagnosis import _returned_page_failure
  for count in [30,3000]:
   raw=('# Heading\n\n'*count)+'Actual article content.'
   self.assertIsNone(_returned_page_failure(raw,{},{}))
  self.assertEqual(_returned_page_failure('# Heading\n\n'*30+'Enable JavaScript to see products',{}, {})['category'],
                   '仅返回加载或 JavaScript 提示')
 def test_move_and_deployment_notices_with_delivered_code_are_not_notice_only(self):
  from harness.web_fetch.failure_diagnosis import _returned_page_failure
  for notice in ['This page has moved to https://example.test/new','This deployment is temporarily paused']:
   self.assertIsNotNone(_returned_page_failure(notice,{},{}))
   for code in ['```python\nprint("Delivered content")\n```','    print("Delivered content")']:
    self.assertIsNone(_returned_page_failure(notice+'\n\n'+code,{},{}))
 def test_unicode_separators_do_not_shift_markdown_code_line_maps(self):
  for separator in ['\n','\u2028','\u0085']:
   for ending in ['\n','\r\n','\r']:
    raw=('# Guide'+separator+'a'+separator+'b'+separator+'c\n\n```text\nAccess denied\n```\nExplanation.').replace('\n',ending)
    case={'url':'https://example.test','required_facts':[{'id':'missing','alternatives':['Required additional section']}]}
    row=self.record(ok=True,metrics=score_attempt(case,raw.encode(),ok=True))
    with self.subTest(separator=separator,ending=ending):
     self.assertNotEqual(diagnose(row,case,raw)['category'],'返回拦截或验证页')
 def test_error_heading_with_delivered_implementation_is_not_gate_only(self):
  from harness.web_fetch.failure_diagnosis import _returned_page_failure
  for code in ['```python\n'+('print("Delivered content")\n'*100)+'```', '    print("Delivered content")']:
   raw='# HTTP reference\n\n## Access denied\n\n'+code
   self.assertIsNone(_returned_page_failure(raw,{},{}))
  self.assertIsNotNone(_returned_page_failure('# Access denied\nSecurity verification required.',{},{}))
 def test_real_access_gate_with_incidental_identifier_code_remains_a_gate(self):
  from harness.web_fetch.failure_diagnosis import _returned_page_failure
  gate='Loading...\nWhy am I seeing this?\nThe administrator of this website has set up Anubis to protect the server against automated scraping.'
  for identifier in ['request-id: abc','trace_id = xyz','CF-Ray: abc-123']:
   for code in ['```text\n'+identifier+'\n```','    '+identifier]:
    self.assertEqual(_returned_page_failure(gate+'\n\n'+code,{}, {})['category'],'返回拦截或验证页')
 def test_unbound_native_tool_errors_do_not_explain_the_requested_page(self):
  call={'type':'server_tool_use','id':'fetch','name':'web_fetch','input':{'url':'https://example.test'}}
  result={'type':'web_fetch_tool_result','tool_use_id':'fetch','content':{'type':'web_fetch_tool_result_error','error_code':'too_many_requests'}}
  variants=[[{**call,'input':{'url':'https://other.test'}},result],
   [call,{**result,'tool_use_id':'other'}],[call,call,result],[result,call],
   [call,{k:v for k,v in result.items() if k!='tool_use_id'}]]
  row=self.record(status_code=200,error_type='tool_error')
  for blocks in variants:
   self.assertEqual(diagnose(row,{'url':'https://example.test'},'',native_raw=json.dumps({'content':blocks}))['category'],'返回结果校验失败')
 def test_anubis_asset_example_does_not_make_documentation_a_gate(self):
  for asset in ['/.within.website/x/cmd/anubis/static/example.js','/.cerberus/static/example.js']:
   for code in ['```text\n'+asset+'\n```','    '+asset]:
    raw='# Configuration\nUse this configuration to protect the website.\n\n'+code
    case={'url':'https://example.test','required_facts':[{'id':'missing','alternatives':['Required additional section']}]}
    row=self.record(ok=True,metrics=score_attempt(case,raw.encode(),ok=True))
    with self.subTest(asset=asset,code=code):
     self.assertNotEqual(diagnose(row,case,raw)['category'],'返回拦截或验证页')
   raw='Making sure you are not a bot to protect this website.\n![Check]('+asset+')'
   row=self.record(ok=True,metrics=score_attempt(case,raw.encode(),ok=True))
   self.assertEqual(diagnose(row,case,raw)['category'],'返回拦截或验证页')
 def test_loading_label_with_delivered_code_is_not_a_shell(self):
  for listing in ["```python\nprint('Delivered example')\n```", "    print('Delivered example')"]:
   for label in ['Loading...', '# Loading', 'Please enable JavaScript']:
    for same_reference in [False, True]:
     raw=label+'\n\n'+listing
     with self.subTest(listing=listing,label=label,same_reference=same_reference):
      case={'url':'https://example.test','required_facts':[{'id':'missing','alternatives':['Additional required section']}],
            'ground_truth_main_content':raw if same_reference else ''}
      row=self.record(ok=True,metrics=score_attempt(case,raw.encode(),ok=True))
      self.assertNotEqual(diagnose(row,case,raw)['category'],'仅返回加载或 JavaScript 提示')
 def test_video_fallback_beside_real_content_does_not_replace_contract_failure(self):
  raw="# Product details\nModel Alpha costs $20.\nYour browser doesn't support HTML5 video."
  case={'url':'https://example.test','required_facts':[{'id':'missing','alternatives':['Specifications']} ]}
  row=self.record(ok=True,metrics=score_attempt(case,raw.encode(),ok=True))
  self.assertNotEqual(diagnose(row,case,raw)['category'],'返回媒体兼容提示，未交付目标内容')
 def test_complete_compatibility_notices_are_distinct_from_delivered_content(self):
  notices=[
   ("# Video\n\nYour browser doesn't support HTML5 video. Here is a link to the video instead.",'返回媒体兼容提示，未交付目标内容'),
   ('# 您的浏览器版本过低哦\n\n亲爱的小伙伴，您当前使用的浏览器版本过低，已无法正常访问此页面。您可以通过 升级浏览器 或 下载桌面端 继续访问，感谢您的支持与陪伴～\n\n下载桌面客户端\n支持Win7以上系统\n升级您的浏览器\n- Chrome 谷歌浏览器\n- Firefox 火狐浏览器\n©2023 Example','返回媒体兼容提示，未交付目标内容'),
   ('Example Course\n\n# JS Rendering\n\n## Challenge\n\nEnable JavaScript to see products','仅返回加载或 JavaScript 提示'),
   ('The Map application supports most recent browsers, view supported browsers.\n\nJavascript must be enabled to view our maps. To access earthquake information without using javascript, use our ATOM Feed or our other feeds.','仅返回加载或 JavaScript 提示')]
  for raw,label in notices:
   for extra in ['', '\n\nProduct Alpha costs $20.', '\n\n```text\nDelivered example\n```']:
    with self.subTest(raw=raw,extra=extra):
     case={'url':'https://example.test','required_facts':[{'id':'missing','alternatives':['Required additional section']}]}
     row=self.record(ok=True,metrics=score_attempt(case,(raw+extra).encode(),ok=True))
     self.assertEqual(diagnose(row,case,raw+extra)['category']==label,not extra)
   # A notice quoted as part of the task's actual reference is target content.
   case={'url':'https://example.test','ground_truth_main_content':raw+'\n\nAdditional reference content.',
    'required_facts':[{'id':'missing','alternatives':['Required additional section']}]}
   row=self.record(ok=True,metrics=score_attempt(case,raw.encode(),ok=True))
   self.assertNotEqual(diagnose(row,case,raw)['category'],label)
 def test_code_example_gate_exclusion_applies_to_long_documents(self):
  for count in [10,1000]:
   for raw,expected in [('# Reference\n'+('Ordinary documentation.\n'*count)+'\n```text\nAccess denied\n```','content'),
                        ('# Access denied\nSecurity verification required.','gate')]:
    with self.subTest(count=count,expected=expected):
     case={'url':'https://example.test','required_facts':[{'id':'missing','alternatives':['Required additional section']}]}
     row=self.record(ok=True,metrics=score_attempt(case,raw.encode(),ok=True))
     label=diagnose(row,case,raw)['category']
     self.assertEqual(label=='返回拦截或验证页',expected=='gate')
 def test_error_examples_and_javascript_widgets_do_not_replace_content_failure(self):
  for raw in ['# HTTP reference\n\n```text\n403 Forbidden\n```\nCheck credentials.',
              '# HTTP reference\n\n    Access denied\n\nExample response.',
              '# Product\nModel Alpha costs $20.\n\nPlease enable JavaScript to view charts.']:
   with self.subTest(raw=raw):
    row=self.record(ok=True,metrics={'content_pass':False,'blocked_page':False,'forbidden_requirement_hits':[]})
    category=diagnose(row,{},raw)['category']
    self.assertNotIn(category,['返回拦截或验证页','仅返回加载或 JavaScript 提示'])
 def test_login_navigation_and_footer_do_not_establish_login_gate(self):
  examples=[
   '# Product directory\n\n登录\n\n## Products\nAvailable products and descriptions.\n\n忘记密码？',
   '# Dictionary\n\n登录\n\nTranslation products\n举报邮箱：contact@example.test',
   '# Sign in\nThis article explains password management and account recovery.',
   '# Directory\n\n登录\n\nEmail address\nPassword\n## Latest articles\nPublic content',
  ]
  for raw in examples:
   with self.subTest(raw=raw):
    row=self.record(ok=True,metrics={'content_pass':False})
    before=deepcopy(row)
    self.assertNotEqual(diagnose(row,{},raw)['category'],'返回登录页')
    self.assertEqual(row,before)
 def test_login_gate_requires_leading_heading_and_credential_field(self):
  for raw in ['# Sign in\nEmail address\nPassword\nForgot password?',
              '登录\n邮箱：\n密码：\n忘记密码？']:
   with self.subTest(raw=raw):
    self.assertEqual(diagnose(self.record(ok=True,metrics={'content_pass':False}),{},raw)['category'],'返回登录页')
 def test_loading_indicator_beside_real_content_is_not_loading_only(self):
  for raw in ['Loading...\n\n## Statistics\nCompleted requests: 1200',
              'Chargement des statistiques…\n\nDemandes soumises\n\n**1200**',
              '# Search plugin\nSet search to true.\n\nLoading...\n\nUse the selector to customize cells.']:
   with self.subTest(raw=raw):
    self.assertNotEqual(diagnose(self.record(ok=True,metrics={'content_pass':False}),{},raw)['category'],'仅返回加载或 JavaScript 提示')
  for raw in ['Loading...', 'Chargement des statistiques…']:
   self.assertEqual(diagnose(self.record(ok=True,metrics={'content_pass':False}),{},raw)['category'],'仅返回加载或 JavaScript 提示')
 def test_loading_with_explicit_bot_challenge_is_access_gate(self):
  raw='![Challenge](/.within.website/x/cmd/anubis/static/img/pensive.webp)\n\nLoading...\n\nThis is a measure against bots and malicious requests similar to a CAPTCHA.'
  self.assertEqual(diagnose(self.record(ok=True,metrics={'content_pass':False}),{},raw)['category'],'返回拦截或验证页')
 def test_body_region_target_count_explains_failure_above_floor(self):
  metrics={'content_pass':False,'body_coverage_pass':False,'body_target_regions':4,
   'body_required_target_regions':5,'body_region_results':[{'id':'footer','pass':False}]}
  d=diagnose(self.record(ok=True,metrics=metrics),{'task_kind':'body'},'Actual article body')
  self.assertEqual(d['category'],'正文范围不完整')
  self.assertIn('4',d['evidence']);self.assertIn('5',d['evidence']);self.assertIn('footer',d['evidence'])
 def test_document_heading_failure_names_declared_section(self):
  metrics={'content_pass':False,'body_coverage_pass':True,'document_structure_pass':False,
   'document_heading_results':[{'id':'section-1','present':False,'pass':False}]}
  case={'task_kind':'body','document_structure':{'headings':[{'text':'Parameters','level':2}]}}
  d=diagnose(self.record(ok=True,metrics=metrics),case,'## Jump to heading: Parameters Parameters\nActual parameter table')
  self.assertEqual(d['category'],'要求的文档章节未被识别')
  self.assertIn('Parameters',d['evidence'])
 def test_horizontal_rules_around_real_listing_are_not_metadata(self):
  raw='---\n\n```\n../\nmovie.mp4.zip 24-Nov-2023 275524128\n```\n\n---'
  r=self.record(ok=True,metrics={'content_pass':False,'resource_pass':False,
   'resource_results':[{'id':'video','pass':False}]})
  d=diagnose(r,{'task_kind':'resource'},raw)
  self.assertEqual(d['category'],'缺少目标资源')
 def test_browser_compatibility_page_precedes_missing_video_link(self):
  raw='# 您的浏览器版本过低哦\n亲爱的小伙伴，您当前使用的浏览器版本过低，已无法正常访问此页面。请升级浏览器。'
  d=diagnose(self.record(ok=True,metrics={'content_pass':False}),{'task_kind':'resource'},raw)
  self.assertEqual(d['category'],'返回媒体兼容提示，未交付目标内容')
 def test_nested_upstream_not_generic_502(self):
  r=self.record();d=diagnose(r,{},json.dumps({'error':{'upstream_status_code':403,'message':'unexpected status code: 403'}}))
  self.assertEqual(d['category'],'源站拒绝该次访问')
 def test_platform_regional_capability_restriction_is_not_origin_rejection(self):
  raw=json.dumps({'error':{'upstream_status_code':403,'message':
   'Use of headers, actions, and the FIRE-1 agent is not allowed by default in your country'}})
  d=diagnose(self.record(error_type='CRAWL_HTTP_403'),{},raw)
  self.assertEqual(d['category'],'平台调用能力受限')
  self.assertEqual(d['stage'],'服务接口')
  self.assertIn('不据此归责源站',d['certainty'])
 def test_platform_capability_rule_does_not_swallow_ordinary_upstream_403(self):
  raw=json.dumps({'error':{'upstream_status_code':403,'message':'unexpected status code: 403'}})
  d=diagnose(self.record(error_type='CRAWL_HTTP_403'),{},raw)
  self.assertEqual(d['category'],'源站拒绝该次访问')
 def test_empty_api_success_is_extraction_failure(self):
  r=self.record(provider='cloudflare-markdown',ok=True,status_code=200);raw='{"success":true,"result":""}'
  r['provider_metadata']={'raw_response_sha256':hashlib.sha256(raw.encode()).hexdigest(),
   'native_answer_projection':{'schema_version':2,'content_pointer':['result'],'content_format':'text'}}
  r['metrics']=score_attempt({'url':'https://example.com'},raw.encode(),ok=True,status_code=200,metadata=r['provider_metadata'])
  apply_request_status(r);self.assertTrue(r['ok']);self.assertEqual(diagnose(r,{},raw)['category'],'正文提取为空')
 def test_unknown_remote_internals_remain_unknown(self):
  d=diagnose(self.record(error_type='CRAWL_UNKNOWN_ERROR'),{},'')
  self.assertEqual(d['category'],'服务取页失败');self.assertIn('未披露',d['certainty'])
 def test_observed_gate_takes_precedence_over_missing_stable_anchors(self):
  case={'url':'https://example.test','task_kind':'body','acceptance_contract':{
   'version':1,'schema':'body_text','minimum_records':0,
   'stable_text_anchors':[{'id':'description','alternatives':['Original target content']}],
   'stable_text_role':'required'}}
  raw="# Making sure you're not a bot!\nPlease complete the security verification."
  metrics=score_attempt(case,raw.encode(),ok=True)
  row=self.record(ok=True,status_code=200,metrics=metrics)
  before=deepcopy(row)
  for provider in ['first-method','second-method']:
   row['provider']=provider
   self.assertEqual(diagnose(row,case,raw)['category'],'返回拦截或验证页')
  self.assertEqual(row['metrics'],before['metrics'])
 def test_report_inventory_and_filters_preserve_observed_page_diagnosis(self):
  from harness.web_fetch.report import case_attrs, failure_category, failure_filters
  raw="# Making sure you're not a bot!\nPlease complete the security verification."
  rows=[];cases={}
  scenarios=(('risk_control',{}),('web',{'page_identity_required':True,'page_identity_status':'mismatch'}),
   ('articles',{'composite_acceptance_pass':False}))
  for track,symptoms in scenarios:
   case={'id':track,'name':track,'category':track,'track':track,'task_kind':'body',
    'url':'https://example.test','required_facts':[{'id':'body','alternatives':['Actual article']}]}
   metrics=score_attempt(case,raw.encode(),ok=True)
   metrics.update(blocked_page=False,stable_blocked_page=False,**symptoms)
   row=self.record(ok=True,status_code=200,case_id=track,metrics=metrics)
   row['diagnosis']=diagnose(row,case,raw)
   self.assertEqual(row['diagnosis']['category'],'返回拦截或验证页')
   self.assertEqual(failure_category(row,case, ctx=RenderContext()),row['diagnosis']['category'])
   self.assertIn('data-failure-category="返回拦截或验证页"',case_attrs(row,case, ctx=RenderContext()))
   rows.append(row);cases[track]=case
  self.assertEqual(failure_filters(rows,cases, ctx=RenderContext())[1][2],[('返回拦截或验证页','返回拦截或验证页')])
  passed=self.record(ok=True,status_code=200,case_id='web',metrics=score_attempt(cases['web'],b'Actual article',ok=True))
  passed['diagnosis']=rows[0]['diagnosis']
  self.assertEqual(failure_category(passed,cases['web'], ctx=RenderContext()),'—')
  self.assertIn('data-failure-category=""',case_attrs(passed,cases['web'], ctx=RenderContext()))
 def test_technical_document_failure_is_not_a_challenge_page(self):
  raw='# HTTP reference\nThe status 403 Forbidden means access was refused.\n'
  metrics=score_attempt({'url':'https://example.test','required_facts':[{'id':'missing','alternatives':['Other required content']}]},raw.encode(),ok=True)
  self.assertNotEqual(diagnose(self.record(ok=True,metrics=metrics),{},raw)['category'],'返回拦截或验证页')
 def test_linked_protection_footer_is_still_an_access_gate(self):
  raw='Loading...\nYou are seeing this because the administrator has set up Anubis to protect the server.\nProtected by [Anubis](https://example.test/anubis).'
  case={'url':'https://example.test','required_facts':[{'id':'body','alternatives':['Original target content']}]}
  row=self.record(ok=True,metrics=score_attempt(case,raw.encode(),ok=True))
  self.assertEqual(diagnose(row,case,raw)['category'],'返回拦截或验证页')
 def test_plain_proof_of_work_page_without_footer_is_an_access_gate(self):
  raw='Loading...\nWhy am I seeing this?\nThe administrator of this website has set up Anubis to protect the server against automated scraping.'
  case={'url':'https://example.test','required_facts':[{'id':'body','alternatives':['Original target content']}]}
  row=self.record(ok=True,metrics=score_attempt(case,raw.encode(),ok=True))
  self.assertEqual(diagnose(row,case,raw)['category'],'返回拦截或验证页')
 def test_reference_heading_does_not_turn_a_real_article_into_a_gate(self):
  raw='# CAPTCHA\nA technical explanation of challenge systems.'
  case={'url':'https://example.test','ground_truth_main_content':raw,'required_facts':[{'id':'missing','alternatives':['Additional detail']}]}
  metrics=score_attempt(case,raw.encode(),ok=True)
  self.assertNotEqual(diagnose(self.record(ok=True,metrics=metrics),case,raw)['category'],'返回拦截或验证页')
 def test_login_loading_metadata_and_media_fallback_are_distinct(self):
  examples=[('# Sign in\nEmail address\nPassword\nForgot password?','返回登录页'),
   ('Please enable JavaScript','仅返回加载或 JavaScript 提示'),
   ('Enable JavaScript to see products','仅返回加载或 JavaScript 提示'),
   ('You need to enable JavaScript','仅返回加载或 JavaScript 提示'),
   ('Please wait...','仅返回加载或 JavaScript 提示'),
   ('# JS Rendering\nEnable JavaScript to see products','仅返回加载或 JavaScript 提示'),
   ('Javascript must be enabled to view our earthquake maps.','仅返回加载或 JavaScript 提示'),
   ('This deployment is temporarily paused\n`request-id`','返回站点部署暂停提示'),
   ('---\ntitle: Application\n---\n','仅返回页面元信息，没有正文'),
   ("Your browser doesn't support HTML5 video. Here is a link instead.",'返回媒体兼容提示，未交付目标内容')]
  for raw,label in examples:
   case={'url':'https://example.test','required_facts':[{'id':'body','alternatives':['Original target content']}]}
   row=self.record(ok=True,metrics=score_attempt(case,raw.encode(),ok=True))
   self.assertEqual(diagnose(row,case,raw)['category'],label)
 def test_move_stub_is_not_a_missing_table_or_proven_redirect_failure(self):
  case={'url':'https://example.test/old','required_facts':[{'id':'target','alternatives':['Target table']} ]}
  stub='This page has moved to [https://example.test/new](https://example.test/new).'
  raw='---\ntitle: This page has moved\n---\n\n'+stub
  row=self.record(ok=True,metrics=score_attempt(case,raw.encode(),ok=True))
  before=deepcopy(row)
  result=diagnose(row,case,raw)
  self.assertEqual(result['category'],'仅返回页面迁移提示，未交付目标内容')
  self.assertIn('不能确定',result['certainty'])
  self.assertEqual(row,before)
  article=stub+'\n\n# Target table\nThe content continues here.'
  # A real article can mention a move without being only a move notice.
  row=self.record(ok=True,metrics=score_attempt(case,b'Other incomplete content',ok=True))
  self.assertNotEqual(diagnose(row,case,article)['category'],result['category'])
 def test_reference_articles_and_fenced_examples_are_not_shells(self):
  examples=[('# Loading example\n```text\nLoading...\n```\nExplanation of the loading state.','仅返回加载或 JavaScript 提示'),
   ('# Sign in\nEmail address\nPassword\nForgot password?','返回登录页'),
   ("Your browser doesn't support HTML5 video. Here is a link instead.",'返回媒体兼容提示，未交付目标内容')]
  for raw,label in examples:
   with self.subTest(label=label):
    case={'url':'https://example.test','ground_truth_main_content':raw,
     'required_facts':[{'id':'missing','alternatives':['Additional required section']}]}
    row=self.record(ok=True,metrics=score_attempt(case,raw.encode(),ok=True))
    self.assertNotEqual(diagnose(row,case,raw)['category'],label)
  raw=examples[0][0]
  case={'url':'https://example.test','required_facts':[{'id':'missing','alternatives':['Additional required section']}]}
  row=self.record(ok=True,metrics=score_attempt(case,raw.encode(),ok=True))
  self.assertNotEqual(diagnose(row,case,raw)['category'],examples[0][1])
 def test_api_server_error_is_not_attributed_to_target_site_or_client_dns(self):
  row=self.record(error_type='api_error',provider_metadata={'api_http_status':504})
  result=diagnose(row,{},'',native_raw='error code: 504\n')
  self.assertEqual(result['category'],'API 接口返回服务错误')
  self.assertEqual(result['stage'],'服务接口')
  self.assertIn('504',result['evidence'])
 def test_successful_stable_checks_do_not_hide_failed_body_checks(self):
  row=self.record(ok=True,metrics={'stable_task_pass':True,'content_pass':False,
   'body_coverage_pass':False,'body_region_results':[{'id':'tail','pass':False}],
   'acceptance_checks':{'records_and_anchors':True,'body':False}})
  result=diagnose(row,{'task_kind':'body'},'Partial page content')
  self.assertEqual(result['category'],'正文范围不完整')
  self.assertIn('tail',result['evidence'])
 def test_component_failure_is_diagnosed_even_when_body_and_records_pass(self):
  row=self.record(ok=True,title='Returned document title',metrics={
   'stable_task_pass':True,'content_pass':True,
   'acceptance_checks':{'records_and_anchors':True,'body':True,'article_title':False}})
  result=diagnose(row,{'task_kind':'body'},'Complete article body')
  self.assertEqual(result['category'],'未交付要求的独立文章标题')
  self.assertIn('Returned document title',result['evidence'])
 def test_native_security_error_is_not_a_bad_key(self):
  row=self.record(status_code=403,error_type='authentication')
  before=deepcopy(row)
  raw=json.dumps({'error':{'type':'security_risk','message':'URL rejected'}})
  self.assertEqual(diagnose(row,{},'',native_raw=raw)['category'],'方法安全限制')
  self.assertEqual(diagnose(row,{},'')['category'],'接口鉴权失败')
  self.assertEqual(row,before)
 def test_native_model_context_limit_is_distinct_from_other_bad_requests(self):
  row=self.record(status_code=400,error_type='api_error')
  raw=json.dumps({'error':{'type':'invalid_request_error','message':'prompt is too long: 1660951 tokens > 1000000 maximum'}})
  self.assertEqual(diagnose(row,{},'',native_raw=raw)['category'],'模型输入容量限制')
  other=json.dumps({'error':{'type':'invalid_request_error','message':'Invalid parameter'}})
  self.assertNotEqual(diagnose(row,{},'',native_raw=other)['category'],'模型输入容量限制')
 def test_native_empty_tool_text_is_delivery_failure_not_unknown_fetch_error(self):
  raw=json.dumps({'content':[{'type':'web_fetch_tool_result','content':{
   'type':'web_fetch_result','content':{'source':{'type':'text','data':''}}}}]})
  payload=json.loads(raw);payload['content'][0]['tool_use_id']='fetch';payload['content'].insert(0,{'type':'server_tool_use','id':'fetch','name':'web_fetch','input':{'url':'https://example.test'}});raw=json.dumps(payload)
  row=self.record(status_code=200,error_type='tool_error')
  self.assertEqual(diagnose(row,{'url':'https://example.test'},'',native_raw=raw)['category'],'正文提取为空')
 def test_empty_answer_and_api_bad_request_have_specific_observed_categories(self):
  empty=self.record(error_type='empty_content',provider_metadata={'api_http_status':200})
  self.assertEqual(diagnose(empty,{},'')['category'],'正文提取为空')
  rejected=self.record(error_type='api_error',provider_metadata={'api_http_status':400})
  result=diagnose(rejected,{},'',native_raw='{"error":{"message":"invalid request parameters"}}')
  self.assertEqual(result['category'],'API 拒绝请求')
  self.assertIn('不能断定',result['certainty'])
 def test_native_tool_diagnosis_uses_final_result_without_scoring_model_text(self):
  def block(content):return {'type':'web_fetch_tool_result','tool_use_id':'fetch','content':content}
  call={'type':'server_tool_use','id':'fetch','name':'web_fetch','input':{'url':'https://example.test'}}
  binary={'type':'web_fetch_result','content':{'source':{'type':'base64','media_type':'application/pdf','data':'JVBERi0='}}}
  error={'type':'web_fetch_tool_result_error','error_code':'url_not_accessible'}
  row=self.record(status_code=200,error_type='tool_error')
  for blocks,expected in [([block(error),block(binary)],'返回原生 PDF，未提供所需文字'),([block(binary),block(error)],'抓取工具报告网址无法访问')]:
   raw=json.dumps({'content':[call]+blocks+[{'type':'text','text':'Everything worked'}]})
   self.assertEqual(diagnose(row,{'url':'https://example.test'},'',native_raw=raw)['category'],expected)
  raw=json.dumps({'content':[call,block({'type':'web_fetch_tool_result_error','error_code':'too_many_requests'})]})
  self.assertEqual(diagnose(row,{'url':'https://example.test'},'',native_raw=raw)['category'],'抓取工具报告限流')
 def test_timeout_option_name_is_not_timeout_error(self):
  raw=json.dumps({'errors':[{'message':'Execution context was destroyed. Check waitForTimeout options.'}]})
  self.assertEqual(diagnose(self.record(),{},raw)['category'],'浏览器执行上下文中断')
  self.assertEqual(diagnose(self.record(),{},'Check waitForTimeout options.')['category'],'服务取页失败')
  self.assertEqual(diagnose(self.record(error_type='request_timeout'),{},'')['category'],'加载 / 提取超时')
 def test_explicit_output_rejection_precedes_incidental_timeout_configuration(self):
  for debug in ['timeout_ms=40500','request_timeout_ms=45000','timeout=45000','"timeout": 45000']:
   message='DEBUG waiting '+debug+' stage=Load\nError: failed to fetch\nReason: raw download output only supports automatic output or --dump json'
   row=self.record(error_type='tool_error',error_message=message)
   before=deepcopy(row)
   result=diagnose(row,{'task_kind':'body'},'')
   self.assertEqual(result['category'],'不支持所需输出格式')
   self.assertEqual(result['stage'],'内容交付')
   self.assertIn('raw download output only supports',result['evidence'])
   self.assertNotIn(debug,result['evidence'])
   self.assertEqual(row,before)
 def test_debug_timeout_fields_do_not_establish_a_timeout(self):
  for debug in ['timeout_ms=40500','request_timeout_ms=45000','timeout=45000','"timeout": 45000']:
   self.assertEqual(diagnose(self.record(error_type='tool_error',error_message=debug),{},'')['category'],'服务取页失败')
  for message in ['request timed out','Timeout 45000ms exceeded','deadline exceeded']:
   self.assertEqual(diagnose(self.record(error_type='tool_error',error_message=message),{},'')['category'],'加载 / 提取超时')
  self.assertEqual(diagnose(self.record(error_type='request_timeout'),{},'')['category'],'加载 / 提取超时')

 def test_capability_and_security_separated(self):
  for code,expected in [('WEB_REDIRECT_BLOCKED','方法禁止跨站跳转'),('WEB_UNSUPPORTED_CONTENT_TYPE','不支持输入类型'),('WEB_BLOCKED_URL','方法安全限制')]:
   self.assertEqual(diagnose(self.record(error_type=code),{},'')['category'],expected)
 def test_entry_binding_failure_does_not_claim_every_field_absent(self):
  r=self.record(ok=True,status_code=200,metrics={'content_pass':False,'length_pass':True,
    'fact_results':[{'id':'entry-1-price','pass':False,'match_scope':'entry'}]})
  d=diagnose(r,{'track':'dynamic','task_kind':'body'},'A product and some text')
  self.assertEqual(d['category'],'条目未完整匹配')
  self.assertIn('不表示每个字段都不存在',d['evidence'])
 def test_declared_body_truncation_has_specific_failure(self):
  r=self.record(ok=True,status_code=200,metrics={
   'content_pass':False,
   'declared_truncation_hits':['(Content truncated. Fetch a more specific URL or section for the full text.)'],
  })
  d=diagnose(r,{'task_kind':'body'},'')
  self.assertEqual(d['category'],'正文范围不完整')
  self.assertIn('明确声明',d['evidence'])
 def test_target_only_resource_extras_have_specific_failure(self):
  r=self.record(ok=True,status_code=200,metrics={
   'resource_pass':False,
   'resource_results':[{'id':'hero','pass':True}],
   'unexpected_resource_urls':['https://example.test/logo.png'],
  })
  d=diagnose(r,{'task_kind':'resource'},'')
  self.assertEqual(d['category'],'返回非目标资源')
  self.assertIn('logo.png',d['evidence'])
 def test_missing_target_with_extra_does_not_claim_target_hit(self):
  r=self.record(ok=True,status_code=200,metrics={
   'resource_pass':False,
   'resource_results':[{'id':'hero','pass':False}],
   'unexpected_resource_urls':['https://example.test/logo.png'],
  })
  d=diagnose(r,{'task_kind':'resource'},'')
  self.assertEqual(d['category'],'缺少目标资源')
  self.assertIn('hero',d['evidence'])
  self.assertIn('logo.png',d['evidence'])
  self.assertNotIn('目标资源已命中',d['evidence'])


class UnifiedTextFailureTests(unittest.TestCase):
    tracks = ('web', 'dynamic', 'document', 'challenge')
    links = '[Alpha](/item/1)\n[Beta](/item/2)\n[Gamma](/item/3)'
    base_url = 'https://example.test/catalog'

    def contract(self, **extra):
        return dict(version=1, schema='named_link', minimum_records=3,
                    hosts=['example.test'], entry_path=r'/item/\d+', **extra)

    def record(self, metrics, **extra):
        return dict(provider='test', case_id='case', ok=True, status_code=200,
                    provider_metadata={}, metrics=metrics, **extra)

    def assert_category(self, metrics, expected, **case_fields):
        for track in self.tracks:
            for kind in ('body', 'structure') if 'stable_task_pass' in metrics else ('body',):
                with self.subTest(track=track, kind=kind, expected=expected):
                    case = dict(track=track, task_kind=kind, **case_fields)
                    record = self.record(metrics)
                    before = deepcopy((record, case))
                    result = diagnose(record, case, '')
                    self.assertEqual(result['category'], expected)
                    self.assertEqual(result['stage'], '内容核验')
                    self.assertEqual((record, case), before)
        return result

    def test_prompt_diagnostics_do_not_replace_missing_target_reason(self):
        contract = self.contract(page_patterns=['Catalog'], stable_text_anchors=[
            {'id': 'heading', 'alternatives': ['Browse products']}])
        metrics = evaluate_stable_task('Access denied\n' + self.links, contract, self.base_url)
        self.assertTrue(metrics['stable_structure_pass'])
        self.assertTrue(metrics['stable_blocked_page'])
        self.assertNotIn('blocked_page', metrics['stable_task_errors'])
        result = diagnose(self.record(metrics), {'task_kind': 'body', 'acceptance_contract': contract}, '')
        self.assertIsNotNone(result)
        self.assertNotIn('blocked_page', result['evidence'])

    def test_qualified_content_with_diagnostic_hint_has_no_failure(self):
        facts = [{'id': 'target', 'alternatives': ['Required target content']}]
        metrics = evaluate_content('Required target content\nAccess denied', [], required_facts=facts,
            diagnostic_any=['Access denied'])
        self.assertEqual(metrics['diagnostic_hits'], ['Access denied'])
        self.assertIsNone(diagnose(self.record(metrics), {'task_kind': 'body'}, ''))
        missing = evaluate_content('Access denied', [], required_facts=facts, diagnostic_any=['Access denied'])
        self.assertFalse(missing['content_pass'])
        self.assertIsNotNone(diagnose(self.record(missing), {'task_kind': 'body'}, ''))

    def test_prompt_diagnostics_do_not_veto_delivered_resource(self):
        for heading in ("# Making sure you're not a bot!", '# 验证中心'):
            metrics = evaluate_content(heading, [])
            metrics.update(resource_pass=True, resource_results=[{'id': 'hero', 'pass': True}])
            self.assertTrue(metrics['blocked_page'])
            self.assertIsNone(diagnose(self.record(metrics), {'task_kind': 'resource'}, ''))

    def test_too_many_records_reports_upper_bound_not_too_few(self):
        contract = self.contract(maximum_records=3)
        metrics = evaluate_stable_task(self.links + '\n[Delta](/item/4)', contract, self.base_url)
        self.assertEqual(metrics['stable_task_errors'], ['too_many_records'])
        self.assertEqual(metrics['stable_unique_record_count'], 4)
        result = self.assert_category(metrics, '有效条目过多', acceptance_contract=contract)
        self.assertIn('4 条', result['evidence'])
        self.assertIn('最多允许 3 条', result['evidence'])
        self.assertNotIn('不足', result['evidence'])

    def test_stable_anchor_and_ordinary_fact_missing_share_label(self):
        anchor = {'id': 'heading', 'alternatives': ['Browse products']}
        contract = self.contract(stable_text_anchors=[anchor])
        stable = evaluate_stable_task(self.links, contract, self.base_url)
        body = evaluate_content(self.links, [], required_facts=[anchor])
        self.assertEqual(stable['stable_task_errors'], ['missing_stable_anchor:heading'])
        for metrics in (stable, body):
            result = self.assert_category(metrics, '缺少关键信息')
            self.assertIn('heading', result['evidence'])
        identity = evaluate_stable_task(self.links, self.contract(page_patterns=['Catalog']), self.base_url)
        self.assert_category(identity, '缺少关键信息')
        marker = evaluate_content('Other description', ['Browse products'])
        self.assert_category(marker, '缺少关键信息')

    def test_matched_entry_fact_does_not_mask_missing_body_fact(self):
        metrics = {'content_pass': False, 'length_pass': True, 'fact_results': [
            {'id': 'entry', 'pass': True, 'match_scope': 'entry'},
            {'id': 'heading', 'pass': False}]}
        result = self.assert_category(metrics, '缺少关键信息')
        self.assertIn('heading', result['evidence'])

    def test_record_shortfall_uses_real_counts_for_stable_and_legacy_tasks(self):
        stable = evaluate_stable_task('[Alpha](/item/1)', self.contract(), self.base_url)
        self.assert_category(stable, '有效条目不足')
        body = evaluate_content('entry-1', [], required_patterns=[
            {'id': 'entries', 'pattern': r'entry-\d+', 'minimum': 3}])
        self.assert_category(body, '有效条目不足')
        from lexbench_webfetch.dynamic_lists import evaluate_dynamic_list
        for track in self.tracks:
            legacy = evaluate_dynamic_list('[Alpha](/item/1)',
                {'hosts': ['example.test'], 'entry_path': r'/item/\d+', 'minimum_entries': 5}, self.base_url)
            result = diagnose(self.record(legacy), {'track': track, 'task_kind': 'structure'}, '')
            self.assertEqual(result['category'], '有效条目不足')
            self.assertIn('至少需要 5 条', result['evidence'])

    def test_duplicate_and_incomplete_records_keep_distinct_labels(self):
        # A finite scope makes a malformed table row a required record. An
        # open-ended at-least-N contract intentionally treats extra incomplete
        # candidates as parse noise and reports only a complete-record shortfall.
        contract = dict(version=1, schema='product', minimum_records=2, maximum_records=2)
        for content, expected, error in (
            ('Alpha\n$10\n\nAlpha\n$10', '条目重复', 'duplicate_records'),
            ('| Name | Price |\n| --- | --- |\n| Alpha | $10 |\n| Beta | invalid |',
             '字段格式或记录不完整', 'incomplete_records')):
            metrics = evaluate_stable_task(content, contract)
            self.assertIn(error, metrics['stable_task_errors'])
            self.assert_category(metrics, expected)
        malformed = evaluate_stable_task('[Broken](https://[invalid/item/1)', self.contract(), self.base_url)
        self.assertIn('invalid_link_output', malformed['stable_task_errors'])
        self.assert_category(malformed, '字段格式或记录不完整')

    def test_unrecognized_stable_error_does_not_invent_record_shortfall(self):
        for errors in ([], ['future_contract_rule'], ['request_ineligible']):
            result = self.assert_category({'stable_task_pass': False, 'stable_task_errors': errors},
                                         '任务规则未满足')
            self.assertNotIn('不足', result['evidence'])
            self.assertNotIn('记录 0', result['evidence'])

    def test_legacy_enough_links_with_missing_fields_is_not_shortfall(self):
        for track in self.tracks:
            for coverage, expected in ((0.5, '字段格式或记录不完整'), (1, '内容结构不完整')):
                metrics = dict(named_entry_count=5, minimum_entries=5,
                               structure_pass=False, list_field_coverage=coverage)
                result = diagnose(self.record(metrics), {'track': track, 'task_kind': 'structure'}, '')
                self.assertEqual(result['category'], expected)

    def test_request_error_priority_is_unchanged_across_text_tracks(self):
        metrics = evaluate_stable_task('Access denied\n' + self.links, self.contract(), self.base_url)
        for track in self.tracks:
            for error, status, expected in (
                ('authentication', 403, '接口鉴权失败'),
                ('rate_limit', 429, '限流 / 配额'),
                ('request_timeout', 504, '加载 / 提取超时'),
                ('CRAWL_HTTP_403', 502, '源站拒绝该次访问'),
                ('WEB_REDIRECT_BLOCKED', 502, '方法禁止跨站跳转'),
                ('dns', 502, '域名解析失败'),
                ('provider_exception', 502, '本地适配器执行失败')):
                with self.subTest(track=track, error=error):
                    record = self.record(metrics)
                    record.update(ok=False, status_code=status, error_type=error)
                    result = diagnose(record, {'track': track, 'acceptance_contract': self.contract()}, '')
                    self.assertEqual(result['category'], expected)

    def test_filters_deduplicate_normalized_labels_and_keep_pass_fail_partition(self):
        from harness.web_fetch.report import case_attrs, failure_category, failure_filters, filter_controls
        anchor = {'id': 'heading', 'alternatives': ['Browse products']}
        stable = evaluate_content(self.links, [], acceptance_contract=self.contract(stable_text_anchors=[anchor]),
                                  base_url=self.base_url)
        ordinary = evaluate_content(self.links, [], required_facts=[anchor])
        passed = evaluate_content('Browse products\n' + self.links, [],
            acceptance_contract=self.contract(stable_text_anchors=[anchor]), base_url=self.base_url)
        rows, cases = [], {}
        for track in self.tracks:
            case = dict(category='test', track=track, task_kind='body')
            cases[track] = case
            for metrics in (stable, ordinary, passed):
                record = self.record(deepcopy(metrics))
                record['case_id'] = track
                before = deepcopy(record)
                rows.append(record)
                category = failure_category(record, case, ctx=RenderContext())
                record['diagnosis'] = diagnose(record, case, '')
                self.assertEqual(failure_category(record, case, ctx=RenderContext()), category)
                self.assertEqual(record['metrics'], before['metrics'])
                attrs = case_attrs(record, case, ctx=RenderContext())
                if metrics['content_pass']:
                    self.assertIsNone(record['diagnosis'])
                    self.assertIn('data-result="pass"', attrs)
                    self.assertIn('data-failure-category=""', attrs)
                else:
                    self.assertIn('data-result="fail"', attrs)
                    self.assertIn('data-failure-stage="task"', attrs)
                    self.assertIn('data-failure-category="缺少关键信息"', attrs)
        filters = failure_filters(rows, cases, ctx=RenderContext())
        self.assertEqual(filters[1][2], [('缺少关键信息', '缺少关键信息')])
        html = filter_controls([('result', '结果', [('pass', '任务通过'), ('fail', '任务失败')])] + filters, ctx=RenderContext())
        self.assertIn('value="fail" selected', html)
        for key in ('failureStage', 'failureCategory'):
            self.assertRegex(html, 'data-filter="' + key + '"[^>]*><option value="">全部</option>')

    def test_passed_stable_task_ignores_legacy_failure_metrics(self):
        metrics = evaluate_stable_task(self.links, self.contract(), self.base_url)
        metrics.update(content_pass=False, length_pass=False, list_task_pass=False)
        for track in self.tracks:
            self.assertIsNone(diagnose(self.record(metrics), {'track': track, 'task_kind': 'body'}, ''))


def test_timeout_names_the_limit_the_error_reports_not_the_call_budget():
    from harness.web_fetch.failure_diagnosis import _timeout_limit_note
    reported = _timeout_limit_note('Page.goto: Timeout 15000ms exceeded.', 17012)
    assert '15 s' in reported and '17.0 s' in reported and '不是评测' in reported
    unreported = _timeout_limit_note('Request timed out', 300000)
    assert '未说明' in unreported and '300.0 s' in unreported


def test_missing_documentation_header_is_publishable_without_losing_expected_text():
    from harness.reporting.publication_privacy import publication_risk
    from harness.web_fetch.failure_diagnosis import _stable_failure

    case = {'acceptance_contract': {'stable_text_anchors': [
        {'id': 'api-key', 'alternatives': ['X-API-Key']},
        {'id': 'authorization', 'alternatives': ['Authorization header']},
    ]}}
    _, _, proof = _stable_failure({'stable_task_errors': [
        'missing_stable_anchor:api-key', 'missing_stable_anchor:authorization']}, case)
    assert 'X-API-Key' in proof and 'Authorization header' in proof
    assert publication_risk(proof.encode()) is None
