<?php
// 僅供主機上的 WP-CLI eval-file 使用。主機服務會依 WordPress 安裝目錄序列化請求。
if ( PHP_SAPI !== 'cli' || ! defined( 'WP_CLI' ) || ! WP_CLI ) {
    exit;
}

ini_set( 'display_errors', '0' );
$level = ob_get_level();
ob_start();
$failure = 'WordPress 作業未完成，請檢查多站台設定。';
$require = static function ( $condition, $message ) use ( &$failure ) {
    if ( ! $condition ) {
        $failure = $message;
        throw new RuntimeException();
    }
};

$provision = static function ( $raw ) use ( $require ) {
    global $wp_version;
    $invalid = '請檢查主站、網域與建站任務資料。';
    $require( is_string( $raw ) && strlen( $raw ) <= 8192, $invalid );
    $input = json_decode( $raw, true, 4 );
    foreach ( array( 'action', 'network', 'domain', 'title', 'key' ) as $field ) {
        $require( isset( $input[ $field ] ) && is_string( $input[ $field ] ), $invalid );
    }
    $action  = $input['action'];
    $network = $input['network'];
    $domain  = $input['domain'];
    $key     = $input['key'];
    $require( in_array( $action, array( 'check', 'create' ), true ), $invalid );
    $require( is_multisite() && version_compare( $wp_version, '5.9', '>=' ),
        '請先啟用 WordPress 5.9 以上版本的多站台功能。' );

    // 不能只信任 --url 或使用者傳入的網址。核對網路記錄與主站的實際首頁。
    $net = get_network();
    $main = (int) get_main_site_id();
    $require( $net && $main > 0 && (int) get_current_blog_id() === $main
        && $network === 'https://' . strtolower( $net->domain ) . rtrim( $net->path, '/' )
        && $network === rtrim( get_blog_option( $main, 'home' ), '/' ),
        '主站網址與 WordPress 多站台設定不符，請核對 HTTPS 主站。' );
    $require( wp_is_application_passwords_available(), '請確認主站使用 HTTPS 並啟用應用程式密碼。' );

    $reply = array( 'ok' => true, 'network' => $network, 'domain' => $domain );
    if ( '' === $domain ) {
        $require( 'check' === $action && '' === $key, $invalid );
        return $reply;
    }
    $require( preg_match( '/^[a-f0-9]{32}$/D', $key ) && strlen( $domain ) <= 253
        && filter_var( $domain, FILTER_VALIDATE_DOMAIN, FILTER_FLAG_HOSTNAME )
        && preg_match( '/^[a-z0-9.-]+\.(?:[a-z]{2,63}|xn--[a-z0-9-]+)$/D', $domain )
        && ! preg_match( '/\.(?:local|localhost|internal|lan|home\.arpa)$/D', $domain ), $invalid );
    $title = sanitize_text_field( $input['title'] );
    $require( 'check' === $action || ( '' !== $title && preg_match( '/^[^\p{Cc}]{1,200}$/uD', $input['title'] ) ),
        '請提供 1 至 200 字的網站名稱。' );

    $conflict = '此網域或任務已有其他站台使用，不會覆寫。';
    $require( $domain !== strtolower( $net->domain ), $conflict );
    $owner = hash( 'sha256', 'serpwatch-site:' . $key );
    $marker = '_serpwatch_site_owner';
    $url = 'https://' . $domain;
    $login = 'sw_author_' . substr( hash( 'sha256', 'login:' . $owner ), 0, 24 );
    $email = $login . '@example.invalid';
    $check_site = static function () use ( $domain, $owner, $marker, $net, $main, $require, $conflict ) {
        // 不限目前網路、路徑或狀態，避免接管其他網路、子目錄或已封存的站台。
        $by_name = get_sites( array( 'domain' => $domain, 'number' => 2 ) );
        $by_job = get_sites( array( 'meta_key' => $marker, 'meta_value' => $owner, 'number' => 2 ) );
        if ( array() === $by_name && array() === $by_job ) {
            return 0;
        }
        $require( count( $by_name ) === 1 && count( $by_job ) === 1, $conflict );
        $site = $by_name[0];
        $id = (int) $site->blog_id;
        $require( $id > 0 && $id !== $main && $id === (int) $by_job[0]->blog_id
            && (int) $site->network_id === (int) $net->id && $domain === $site->domain
            && '/' === $site->path && ! $site->archived && ! $site->spam && ! $site->deleted
            && get_site_meta( $id, $marker, true ) === $owner && wp_is_site_initialized( $id ), $conflict );
        return $id;
    };
    $id = $check_site();
    $bad_user = '專用作者的身分或權限不符，不會變更既有帳號。';
    $existing = get_user_by( 'login', $login );
    $require( $existing ? $id > 0 : ! email_exists( $email ), $bad_user );
    if ( ! $id ) {
        if ( 'check' === $action ) {
            return $reply;
        }
        // 這項核心檢查可能寫入快取選項，只在建立時執行。
        $require( is_site_meta_supported(), '請先完成 WordPress 多站台資料庫升級。' );
        // 在初始化時寫入標記和 HTTPS 設定，絕不事後接管無標記的既有站台。
        // 不以專用作者充當建站管理員，網路超級管理員可直接管理新站。
        $created = wp_insert_site( array(
            'network_id' => (int) $net->id,
            'domain'     => $domain,
            'path'       => '/',
            'public'     => 1,
            'user_id'    => 0,
            'title'      => wp_slash( $title ),
            'options'    => array( 'home' => $url, 'siteurl' => $url ),
            'meta'       => array( $marker => $owner ),
        ) );
        $require( is_int( $created ) && $created > 0, 'WordPress 無法建立子站，請檢查網域與資料庫設定。' );
        $id = $check_site();
        $require( $id === $created, $conflict );
    }

    switch_to_blog( $id );
    try {
        $require( (int) get_current_blog_id() === $id && $url === get_option( 'home' )
            && $url === get_option( 'siteurl' ), '子站的 HTTPS 網址不符，請核對網域對應。' );
        $signature = hash( 'sha256', $owner . ':' . $id . ':' . $url );
        $author_key = '_serpwatch_author_owner';
        if ( ! $existing ) {
            if ( 'check' === $action ) {
                return $reply;
            }
            // 必須在子站上下文建立帳號，避免在主站獲得預設角色。
            $uid = wp_insert_user( array(
                'user_login'   => $login,
                'user_email'   => $email,
                'user_pass'    => wp_generate_password( 64, true, true ),
                'display_name' => wp_slash( $title ),
                'role'         => 'author',
                'meta_input'   => array( $author_key => $signature, 'primary_blog' => $id ),
            ) );
            $require( is_int( $uid ) && $uid > 0, '無法建立 WordPress 專用作者。' );
        } else {
            $uid = (int) $existing->ID;
        }
        $user = get_userdata( $uid );
        $blogs = get_blogs_of_user( $uid, true );
        $require( $user && $login === $user->user_login && $email === $user->user_email
            && get_user_meta( $uid, $author_key, true ) === $signature
            && ! $user->spam && ! $user->deleted && ! is_super_admin( $uid )
            && count( $blogs ) === 1 && isset( $blogs[ $id ] )
            && $user->caps === array( 'author' => true ) && user_can( $user, 'publish_posts' )
            && ! user_can( $user, 'edit_others_posts' ) && ! user_can( $user, 'manage_options' )
            && ! user_can( $user, 'edit_users' ) && ! user_can( $user, 'manage_network' ), $bad_user );
        $require( wp_is_application_passwords_available_for_user( $user ), '子站未開放作者使用應用程式密碼。' );
        if ( 'check' === $action ) {
            return $reply;
        }

        // 只輪替同一專用作者、同一任務的應用程式密碼。新密碼建立成功後才移除舊密碼。
        $app_id = vsprintf( '%s%s-%s-5%.3s-8%.3s-%s%s%s', str_split( substr( $signature, 0, 32 ), 4 ) );
        $previous = WP_Application_Passwords::get_user_application_passwords( $uid );
        $issued = WP_Application_Passwords::create_new_application_password( $uid, array(
            'app_id' => $app_id,
            'name'   => 'SerpWatch ' . wp_generate_uuid4(),
        ) );
        $require( is_array( $issued ) && ! empty( $issued[0] ) && ! empty( $issued[1]['uuid'] ),
            '無法建立 WordPress 應用程式密碼。' );
        foreach ( $previous as $item ) {
            if ( ( $item['app_id'] ?? '' ) === $app_id ) {
                $removed = WP_Application_Passwords::delete_application_password( $uid, $item['uuid'] );
                if ( true !== $removed ) {
                    WP_Application_Passwords::delete_application_password( $uid, $issued[1]['uuid'] );
                    $require( false, '無法輪替應用程式密碼，請核對子站專用作者。' );
                }
            }
        }
        return $reply + array( 'username' => $login, 'password' => $issued[0] );
    } finally {
        restore_current_blog();
    }
};

try {
    $result = $provision( stream_get_contents( STDIN, 8193 ) );
} catch ( Throwable $ignored ) {
    // 外掛、資料庫與核心例外可能帶有憑證，僅輸出本檔案中固定的提示。
    $result = array( 'ok' => false, 'error' => $failure );
} finally {
    while ( ob_get_level() > $level ) {
        if ( ! ob_end_clean() ) {
            break;
        }
    }
}
echo json_encode( $result, JSON_UNESCAPED_UNICODE | JSON_UNESCAPED_SLASHES ) . "\n";
