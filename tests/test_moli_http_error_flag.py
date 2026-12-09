import hashlib,sys,tempfile,unittest
from pathlib import Path
from lexbench_webfetch.models import EvalCase
from harness.web_fetch.providers.moli import MoliWebFetchProvider

class NativeHttpErrorFlagTests(unittest.TestCase):
 def test_explicit_native_http_error_flag_retains_body_and_failed_exit(self):
  with tempfile.TemporaryDirectory() as directory:
   binary=Path(directory)/'moli'
   binary.write_text('#!'+sys.executable+'\nimport sys\nif sys.argv[1:]==["--version"]:\n print("moli 1.1.31");raise SystemExit\nassert sys.argv.count("--fail-with-body")==1\nassert sys.argv[sys.argv.index("--log-level")+1]=="info"\nprint("<html><body>Returned HTTP error body</body></html>")\nprint("Error: HTTP status 403",file=sys.stderr)\nraise SystemExit(22)\n', encoding='utf-8');binary.chmod(0o700)
   cfg={'type':'moli_webfetch','binary':str(binary),'expected_reported_version':'moli 1.1.31','expected_binary_sha256':hashlib.sha256(binary.read_bytes()).hexdigest(),'uniform_native_parameters':True,'native_output':'html','native_extra_arguments':['--fail-with-body','--timeout-ms','60000','--http-connect-timeout','15000','--http-timeout','30000','--delay-ms','5000'],'log_level':'info'}
   p=MoliWebFetchProvider('moli-webfetch',cfg);self.assertEqual(p.validate(),[])
   case=EvalCase('http-error','http-error','https://example.com/','test',[],track='web',source_benchmark={'input_media_kind':'html_page'})
   result=p.fetch(case,3);self.assertFalse(result.ok);self.assertEqual(result.metadata['exit_code'],22);self.assertEqual(result.metadata['log_level'],'info');self.assertIn('Returned HTTP error body',result.content)
   self.assertEqual(result.metadata['native_readiness_timeout_ms'],60000);self.assertEqual(result.metadata['http_connect_timeout_ms'],15000);self.assertEqual(result.metadata['http_timeout_ms'],30000);self.assertEqual(result.metadata['native_post_ready_delay_ms'],5000);self.assertEqual(result.metadata['internal_timeout_policy'],'explicit_native_arguments')
