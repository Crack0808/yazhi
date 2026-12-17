"""以 PHP CLI 和記憶體內的 WordPress 替身驗證建站流程，不接觸真實站台或憑證。"""
import json
from pathlib import Path
import shutil
import subprocess
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "deploy" / "serpwatch-site" / "wordpress.php"
PHP = shutil.which("php")
JOB = dict(action="create", network="https://main.example", domain="notes.example", key="a" * 32, title="田野筆記")

FIXTURE = r"""
define('WP_CLI', true);
$wp_version = '6.8';
$main = (object)['domain'=>'main.example', 'id'=>1, 'path'=>'/'];
$sites = $users = $passwords = [];
$current = 1;
$scenario = $argv[2];
function is_multisite() { return $GLOBALS['scenario'] !== 'single'; }
function is_site_meta_supported() { return $GLOBALS['scenario'] !== 'unmigrated'; }
function get_network() { return $GLOBALS['main']; }
function get_main_site_id() { return 1; }
function get_current_blog_id() { return $GLOBALS['current']; }
function get_blog_option($id,$k) { return 'https://main.example/'; }
function wp_is_application_passwords_available() { return true; }
function wp_is_application_passwords_available_for_user($user) { return true; }
function sanitize_text_field($s) { return trim(strip_tags($s)); }
function wp_slash($s) { return addslashes($s); }
function wp_is_site_initialized($id) { return true; }
function get_sites($q) {
    global $sites;
    return array_values(array_filter($sites, function ($s) use ($q) {
        return isset($q['domain']) ? $s->domain === $q['domain']
            : ($s->meta[$q['meta_key']] ?? '') === $q['meta_value'];
    }));
}
function get_site_meta($id,$key,$single) { return $GLOBALS['sites'][$id]->meta[$key] ?? ''; }
function wp_insert_site($args) {
    global $sites, $scenario;
    if ($scenario === 'failure') { echo 'private-output'; throw new Exception('sensitive-error'); }
    $id = count($sites) + 2;
    $sites[$id] = (object)($args + ['blog_id'=>$id, 'deleted'=>0, 'spam'=>0, 'archived'=>0]);
    return $id;
}
function switch_to_blog($id) { $GLOBALS['current'] = $id; }
function restore_current_blog() { $GLOBALS['current'] = 1; }
function get_option($k) { return $GLOBALS['sites'][get_current_blog_id()]->options[$k]; }
function get_user_by($key,$login) {
    foreach ($GLOBALS['users'] as $user) if ($user->user_login === $login) return $user;
    return false;
}
function email_exists($s) { return false; }
function wp_generate_password(...$args) { return 'login-secret'; }
function wp_generate_uuid4() { static $i=0; return 'test-uuid-' . ++$i; }
function wp_insert_user($args) {
    global $users;
    $id = count($users) + 7;
    $users[$id] = (object)($args + ['ID'=>$id, 'spam'=>0, 'deleted'=>0, 'blogs'=>[get_current_blog_id()=>true],
                                    'caps'=>[$args['role']=>true]]);
    return $id;
}
function get_userdata($id) { return $GLOBALS['users'][$id]; }
function get_blogs_of_user($id,$all) { return get_userdata($id)->blogs; }
function get_user_meta($id,$key,$single) { return get_userdata($id)->meta_input[$key] ?? ''; }
function is_super_admin($id) { return $GLOBALS['scenario'] === 'super'; }
function user_can($user,$cap) { return $cap === 'publish_posts'; }
class WP_Application_Passwords {
    static function get_user_application_passwords($id) { return $GLOBALS['passwords'][$id] ?? []; }
    static function create_new_application_password($id,$args) {
        $uuid = wp_generate_uuid4();
        $item = ['uuid'=>$uuid] + $args;
        $GLOBALS['passwords'][$id][$uuid] = $item;
        return ['application-' . $uuid, $item];
    }
    static function delete_application_password($id,$uuid) {
        unset($GLOBALS['passwords'][$id][$uuid]);
        return true;
    }
}
if ($scenario === 'foreign') {
    wp_insert_site(['domain'=>'notes.example','network_id'=>2, 'path'=>'/nested/', 'meta'=>[]]);
}
function snapshot() {
    global $sites,$users,$passwords,$current;
    return serialize([$sites,$users,$passwords,$current]);
}
$baseline = snapshot();
ob_start();
include $argv[1];
$first = ob_get_clean();
if (in_array($scenario, ['check','foreign','single','failure','unmigrated']) && snapshot() !== $baseline) exit(12);
if ($scenario !== 'retry') { echo $first; exit; }
$reply = json_decode($first,true);
if (empty($reply['ok'])) { echo $first; exit; }
if (count($sites)!==1 || count($users)!==1 || $current!==1 || $sites[2]->user_id!==0
    || $sites[2]->title!=='田野筆記' || $users[7]->role!=='author' || $users[7]->blogs!==[2=>true]) exit(13);
$job = ['action'=>'create', 'domain'=>$reply['domain'], 'network'=>$reply['network'],
        'key'=>str_repeat('a',32), 'title'=>'不得覆寫'];
$passwords[7]['other'] = ['app_id'=>'unrelated-app', 'uuid'=>'other'];
$before = snapshot();
$read = $provision(json_encode(['action'=>'check'] + $job));
if (snapshot() !== $before || isset($read['password'])) exit(14);
$second = $provision(json_encode($job));
if ($reply['username'] !== $second['username'] || $reply['password'] === $second['password']
    || count($passwords[7]) !== 2 || !isset($passwords[7]['other']) || $sites[2]->title!=='田野筆記'
    || count($sites)!==1 || count($users)!==1 || $current!==1) exit(15);
function must_refuse($payload) {
    global $provision;
    $before = snapshot();
    try { $provision(json_encode($payload)); }
    catch (RuntimeException $e) { if (snapshot() !== $before) exit(16); return; }
    exit(17);
}
must_refuse(['domain'=>'other.example'] + $job);
must_refuse(['key'=>str_repeat('b',32)] + $job);
$scenario='super'; must_refuse($job);
$scenario='retry'; $users[7]->blogs[1]=true; must_refuse($job);
unset($users[7]->blogs[1]); $users[7]->caps=['administrator'=>true]; must_refuse($job);
$users[7]->caps=['author'=>true]; $users[7]->meta_input=[]; must_refuse($job);
echo $first;
"""


@unittest.skipUnless(PHP, "需要 PHP CLI 才能執行 WordPress 離線測試")
class ProvisionWPTests(unittest.TestCase):
    def request(self, scenario, **overrides):
        payload = json.dumps({**JOB, **overrides}).encode()
        result = subprocess.run([PHP, "-r", FIXTURE, str(SCRIPT), scenario], input=payload,
                                capture_output=True, timeout=10, check=True)
        self.assertEqual(result.stdout.count(b"\n"), 1)
        for private in (b"private-output", b"sensitive-error", b"login-secret", JOB["key"].encode()):
            self.assertNotIn(private, result.stdout)
        return json.loads(result.stdout)

    def test_preflight_has_no_side_effects(self):
        for domain in ("", JOB["domain"]):
            result = self.request("check", action="check", domain=domain, key=JOB["key"] if domain else "")
            self.assertEqual(result, dict(ok=True, network=JOB["network"], domain=domain))

    def test_unrelated_domains_and_invalid_jobs_are_rejected(self):
        for changes in (dict(network="https://other.example"), dict(domain="main.example"),
                        dict(domain="bad.example/path"), dict(key=""), dict(domain=""),
                        dict(action="route"), dict(title=" "), dict(title="筆" * 201)):
            with self.subTest(changes=changes):
                self.assertFalse(self.request("check", **changes)["ok"])
        for scenario in ("single", "foreign", "failure", "super", "unmigrated"):
            with self.subTest(scenario=scenario):
                self.assertEqual(set(self.request(scenario)), {"ok", "error"})

    def test_create_and_retry_only_rotate_the_correct_application_password(self):
        result = self.request("retry")
        self.assertTrue(result["ok"], result.get("error"))
        self.assertEqual(set(result), {"ok", "network", "domain", "username", "password"})
        self.assertTrue(result["password"].startswith("application-"))
