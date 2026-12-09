import unittest
from lexbench_webfetch.models import EvalCase
from harness.web_fetch.providers.moli import MoliWebFetchProvider

class MediaOptionsTests(unittest.TestCase):
 def test_media_only_pdf_override_keeps_native_file_completion(self):
  p=MoliWebFetchProvider('moli-webfetch',{'native_output':'auto','native_extra_arguments_by_media_kind':{'direct_pdf':['--http-timeout','30000']}})
  case=EvalCase('pdf','pdf','https://example.com/no-extension','test',[],track='document',source_benchmark={'input_media_kind':'direct_pdf'})
  self.assertNotIn('--wait-until',p.native_cli_command(case))
 def test_declared_raw_media_keeps_transport_only_and_html_keeps_rendering(self):
  p=MoliWebFetchProvider('moli-webfetch',{'native_output':'auto','native_extra_arguments':['--realtime','--delay-ms','2500'],'native_extra_arguments_by_media_kind':{'direct_pdf':['--http-timeout','30000']}})
  def case(media,url):return EvalCase(media,media,url,'test',[],track='document',source_benchmark={'input_media_kind':media})
  raw=p.native_cli_command(case('direct_pdf','https://example.com/no-extension'))
  html=p.native_cli_command(case('html_page','https://example.com/misleading.pdf'))
  self.assertNotIn('--realtime',raw);self.assertNotIn('--delay-ms',raw);self.assertNotIn('--wait-until',raw)
  self.assertIn('--realtime',html);self.assertIn('--wait-until',html)
 def test_direct_text_format_selection_uses_declaration(self):
  p=MoliWebFetchProvider('moli-webfetch',{'native_output':'html','native_output_by_media_kind':{'direct_text':'markdown'},'native_extra_arguments':[]})
  c=EvalCase('txt','txt','https://example.com/anything','test',[],track='document',source_benchmark={'input_media_kind':'direct_text'})
  argv=p.native_cli_command(c);self.assertEqual(argv[argv.index('--dump')+1],'markdown')
 def test_media_overrides_reject_unknown_kind_and_unsafe_arguments(self):
  for cfg in [{'native_extra_arguments_by_media_kind':{'not-a-media-kind':[]}}, {'native_extra_arguments_by_media_kind':{'direct_pdf':['--insecure-disable-tls-host-verification']}}, {'native_output_by_media_kind':{'direct_pdf':'invented'}}]:
   with self.subTest(cfg=cfg):
    p=MoliWebFetchProvider('moli-webfetch',cfg)
    self.assertTrue(any('media' in x or 'Unsupported native extra argument' in x for x in p.validate()))

 def test_non_string_output_selectors_report_configuration_errors(self):
  for value in ([], {}, ['markdown'], {'format':'markdown'}):
   for cfg in ({'native_output':value}, {'native_output_by_track':{'web':value}}, {'native_output_by_media_kind':{'html_page':value}}):
    with self.subTest(cfg=cfg):
     self.assertTrue(MoliWebFetchProvider('moli-webfetch',cfg).validate())
