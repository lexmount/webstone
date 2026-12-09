import hashlib,sys,tempfile,unittest
from pathlib import Path
from lexbench_webfetch.models import EvalCase
from harness.web_fetch.providers.moli import MoliWebFetchProvider
from harness.web_fetch.retrieval_hints import NATIVE_RETRIEVAL_HINTS

class CategoryOptionsTests(unittest.TestCase):
 def test_explicit_family_arguments_are_executed_and_reported(self):
  with tempfile.TemporaryDirectory() as d:
   binary=Path(d)/'moli'
   binary.write_text('#!'+sys.executable+'\nimport sys\nif sys.argv[1:]==["--version"]:\n print("moli 1.1.31");raise SystemExit\nassert "--realtime" in sys.argv and "--layout" not in sys.argv\nassert sys.argv.count("--with-frames")==1\nassert sys.argv[sys.argv.index("--viewport")+1]=="1920x6000"\nprint("<html><body>Native answer</body></html>")\n', encoding='utf-8');binary.chmod(0o700)
   cfg={'type':'moli_webfetch','binary':str(binary),'expected_reported_version':'moli 1.1.31','expected_binary_sha256':hashlib.sha256(binary.read_bytes()).hexdigest(),'uniform_native_parameters':True,'native_output':'html','wait_until':'networkidle','dynamic_wait_until':'networkidle','native_extra_arguments':['--realtime','--viewport','1920x6000','--with-frames']}
   case=EvalCase('first','first','https://example.com/','test',[],track='dynamic',retrieval_hints=NATIVE_RETRIEVAL_HINTS,source_benchmark={'input_media_kind':'html_page'})
   arguments=cfg.pop('native_extra_arguments')
   for field,value in [('native_extra_arguments',arguments),('native_extra_arguments_by_track',{'dynamic':arguments}),('native_extra_arguments_by_kind',{'body':arguments}),('native_extra_arguments_by_media_kind',{'html_page':arguments})]:
    with self.subTest(field=field):
     p=MoliWebFetchProvider('moli-webfetch',{**cfg,field:value});self.assertEqual(p.validate(),[])
     result=p.fetch(case,3);self.assertTrue(result.ok,result.error_message);self.assertTrue(result.metadata['layout']);self.assertEqual(result.metadata['dump'],'html');self.assertEqual(result.metadata['wait_until'],'networkidle')
 def test_options_are_family_level_and_files_keep_native_delivery(self):
  p=MoliWebFetchProvider('moli-webfetch',{'native_output':'markdown','native_output_by_track':{'document':'auto'},'native_extra_arguments':['--timeout-ms','45000'],'native_extra_arguments_by_track':{'dynamic':['--realtime','--viewport','1920x6000']}})
  a=EvalCase('a','a','https://example.com/a','test',[],track='dynamic');b=EvalCase('b','b','https://example.com/b','test',[],track='dynamic')
  self.assertEqual(p.native_cli_command(a)[:-1],p.native_cli_command(b)[:-1])
  file=EvalCase('file','file','https://example.com/a.png','test',[],track='image',task_kind='file',source_benchmark={'input_media_kind':'direct_image'})
  self.assertNotIn('--dump',p.native_cli_command(file));self.assertNotIn('--wait-until',p.native_cli_command(file))
 def test_unsupported_scripts_output_overrides_and_insecure_flags_are_rejected(self):
  for flag in ['--eval','--wait-selector','--dump','--cookie','--insecure-disable-tls-host-verification','https://example.com']:
   with self.subTest(flag=flag),self.assertRaises(ValueError):MoliWebFetchProvider._validate_native_extra([flag,'x'])
