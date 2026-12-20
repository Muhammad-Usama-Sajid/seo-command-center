<?php
/**
 * Plugin Name:       SEO Command Center Connector
 * Description:       Narrow, approval-only bridge for SEO Command Center: read and write SEO fields (title, meta description, canonical, robots, JSON-LD) and create drafts. It has no delete capability.
 * Version:           0.3.0
 * Requires at least: 6.2
 * Requires PHP:      7.4
 * Author:            SEO Command Center
 * License:           MIT
 * Text Domain:       scc-connector
 *
 * Security model
 * - Every route requires an authenticated user (use a dedicated Editor account with an
 *   Application Password) and checks edit_post / edit_posts for the specific object.
 * - Nothing here deletes or publishes: drafts are created as 'draft' or 'pending' only;
 *   SEO-field writes go through the same capability checks as the post editor.
 * - Writes go to the active SEO plugin's own fields (Yoast, Rank Math, SEOPress) so the
 *   site keeps one source of truth; with no SEO plugin, the connector stores and outputs them.
 * - WordPress 6.9+ with the official MCP Adapter plugin: the same operations are also
 *   registered as abilities (namespace scc-connector) so SEO Command Center can publish
 *   through MCP. Each ability runs the matching REST route internally, so validation and
 *   capability checks live in one place.
 * - Only the person approves; an AI can only propose. Any AI assistant connected to this
 *   site's MCP server (e.g. Claude Desktop) could see these abilities, so every WRITE ability
 *   also needs an approval_key: a random secret that only SEO Command Center holds (in the
 *   owner's OS keychain). The site stores only its sha256 hash (option scc_mcp_key_hash, set
 *   through POST /scc/v1/mcp-key when the owner connects the site). Read abilities need no key.
 *   The REST routes themselves are unchanged: they need the Application Password, as before.
 */

if ( ! defined( 'ABSPATH' ) ) {
	exit;
}

define( 'SCC_CONNECTOR_VERSION', '0.3.0' );

/**
 * Which SEO plugin owns the fields on this site.
 */
function scc_seo_backend() {
	if ( defined( 'WPSEO_VERSION' ) ) {
		return 'yoast';
	}
	if ( defined( 'RANK_MATH_VERSION' ) || class_exists( 'RankMath' ) ) {
		return 'rankmath';
	}
	if ( defined( 'SEOPRESS_VERSION' ) ) {
		return 'seopress';
	}
	return 'scc';
}

/**
 * Field => meta key per backend. robots is handled separately (formats differ).
 */
function scc_meta_keys( $backend ) {
	$map = array(
		'yoast'    => array( 'title' => '_yoast_wpseo_title', 'meta_description' => '_yoast_wpseo_metadesc', 'canonical' => '_yoast_wpseo_canonical' ),
		'rankmath' => array( 'title' => 'rank_math_title', 'meta_description' => 'rank_math_description', 'canonical' => 'rank_math_canonical_url' ),
		'seopress' => array( 'title' => '_seopress_titles_title', 'meta_description' => '_seopress_titles_desc', 'canonical' => '_seopress_robots_canonical' ),
		'scc'      => array( 'title' => '_scc_title', 'meta_description' => '_scc_description', 'canonical' => '_scc_canonical' ),
	);
	return $map[ $backend ];
}

function scc_get_robots( $post_id, $backend ) {
	switch ( $backend ) {
		case 'yoast':
			$parts = array();
			if ( '1' === (string) get_post_meta( $post_id, '_yoast_wpseo_meta-robots-noindex', true ) ) {
				$parts[] = 'noindex';
			}
			if ( '1' === (string) get_post_meta( $post_id, '_yoast_wpseo_meta-robots-nofollow', true ) ) {
				$parts[] = 'nofollow';
			}
			return implode( ', ', $parts );
		case 'rankmath':
			$robots = get_post_meta( $post_id, 'rank_math_robots', true );
			return is_array( $robots ) ? implode( ', ', $robots ) : '';
		case 'seopress':
			$parts = array();
			if ( 'yes' === get_post_meta( $post_id, '_seopress_robots_index', true ) ) {
				$parts[] = 'noindex';
			}
			if ( 'yes' === get_post_meta( $post_id, '_seopress_robots_follow', true ) ) {
				$parts[] = 'nofollow';
			}
			return implode( ', ', $parts );
		default:
			return (string) get_post_meta( $post_id, '_scc_robots', true );
	}
}

function scc_set_robots( $post_id, $backend, $value ) {
	$value    = strtolower( (string) $value );
	$noindex  = false !== strpos( $value, 'noindex' );
	$nofollow = false !== strpos( $value, 'nofollow' );
	switch ( $backend ) {
		case 'yoast':
			update_post_meta( $post_id, '_yoast_wpseo_meta-robots-noindex', $noindex ? '1' : '2' );
			update_post_meta( $post_id, '_yoast_wpseo_meta-robots-nofollow', $nofollow ? '1' : '0' );
			break;
		case 'rankmath':
			$robots = array( $noindex ? 'noindex' : 'index' );
			if ( $nofollow ) {
				$robots[] = 'nofollow';
			}
			update_post_meta( $post_id, 'rank_math_robots', $robots );
			break;
		case 'seopress':
			update_post_meta( $post_id, '_seopress_robots_index', $noindex ? 'yes' : '' );
			update_post_meta( $post_id, '_seopress_robots_follow', $nofollow ? 'yes' : '' );
			break;
		default:
			if ( '' === $value ) {
				delete_post_meta( $post_id, '_scc_robots' );
			} else {
				update_post_meta( $post_id, '_scc_robots', sanitize_text_field( $value ) );
			}
	}
}

/**
 * Current SEO fields of a post/page.
 */
function scc_read_fields( $post_id ) {
	$backend = scc_seo_backend();
	$keys    = scc_meta_keys( $backend );
	$schema  = get_post_meta( $post_id, '_scc_schema', true );
	return array(
		'title'            => (string) get_post_meta( $post_id, $keys['title'], true ),
		'meta_description' => (string) get_post_meta( $post_id, $keys['meta_description'], true ),
		'canonical'        => (string) get_post_meta( $post_id, $keys['canonical'], true ),
		'robots_meta'      => scc_get_robots( $post_id, $backend ),
		'schema_jsonld'    => $schema ? json_decode( $schema, true ) : null,
		'h1'               => get_the_title( $post_id ),
	);
}

function scc_can_edit( WP_REST_Request $request ) {
	$id = (int) $request['id'];
	return $id > 0 && get_post( $id ) && current_user_can( 'edit_post', $id );
}

function scc_rest_routes() {
	register_rest_route(
		'scc/v1',
		'/info',
		array(
			'methods'             => 'GET',
			'permission_callback' => function () {
				return current_user_can( 'edit_posts' );
			},
			'callback'            => function () {
				$user = wp_get_current_user();
				return array(
					'connector'   => SCC_CONNECTOR_VERSION,
					'wordpress'   => get_bloginfo( 'version' ),
					'seo_backend' => scc_seo_backend(),
					'home'        => home_url( '/' ),
					'user'        => $user->user_login,
					'roles'       => $user->roles,
				);
			},
		)
	);

	register_rest_route(
		'scc/v1',
		'/resolve',
		array(
			'methods'             => 'GET',
			'permission_callback' => function () {
				return current_user_can( 'edit_posts' );
			},
			'args'                => array( 'url' => array( 'required' => true, 'type' => 'string' ) ),
			'callback'            => function ( WP_REST_Request $request ) {
				$url  = esc_url_raw( $request['url'] );
				$id   = url_to_postid( $url );
				$path = trailingslashit( (string) wp_parse_url( $url, PHP_URL_PATH ) );
				if ( ! $id && '/' === $path ) {
					$id = (int) get_option( 'page_on_front' );
				}
				if ( ! $id || ! current_user_can( 'edit_post', $id ) ) {
					return new WP_Error( 'scc_not_found', 'No editable post or page at this URL.', array( 'status' => 404 ) );
				}
				return array( 'id' => $id, 'type' => get_post_type( $id ), 'link' => get_permalink( $id ) );
			},
		)
	);

	register_rest_route(
		'scc/v1',
		'/seo/(?P<id>\d+)',
		array(
			array(
				'methods'             => 'GET',
				'permission_callback' => 'scc_can_edit',
				'callback'            => function ( WP_REST_Request $request ) {
					$id = (int) $request['id'];
					return array( 'id' => $id, 'backend' => scc_seo_backend(), 'fields' => scc_read_fields( $id ) );
				},
			),
			array(
				'methods'             => 'POST',
				'permission_callback' => 'scc_can_edit',
				'callback'            => 'scc_write_fields',
			),
		)
	);

	register_rest_route(
		'scc/v1',
		'/redirects',
		array(
			'methods'             => 'POST',
			'permission_callback' => function () {
				return current_user_can( 'edit_others_posts' );
			},
			'callback'            => function ( WP_REST_Request $request ) {
				$from   = '/' . ltrim( (string) wp_parse_url( (string) $request->get_param( 'from' ), PHP_URL_PATH ), '/' );
				$to     = (string) $request->get_param( 'to' );
				$status = (int) $request->get_param( 'status' );
				if ( ! in_array( $status, array( 301, 302, 307, 308 ), true ) ) {
					return new WP_Error( 'scc_status', 'status must be 301, 302, 307 or 308', array( 'status' => 400 ) );
				}
				if ( '' === $to || ( '/' !== $to[0] && ! wp_http_validate_url( $to ) ) ) {
					return new WP_Error( 'scc_to', 'to must be a path or an http(s) URL', array( 'status' => 400 ) );
				}
				$map = get_option( 'scc_redirects', array() );
				$key = untrailingslashit( $from );
				$key = '' === $key ? '/' : $key;
				if ( isset( $map[ $key ] ) ) {
					return new WP_Error( 'scc_exists', 'A redirect for this path already exists.', array( 'status' => 409 ) );
				}
				$map[ $key ] = array( 'to' => $to, 'status' => $status, 'created' => time() );
				update_option( 'scc_redirects', $map, false );
				return array( 'ok' => true, 'from' => $key );
			},
		)
	);

	register_rest_route(
		'scc/v1',
		'/redirects/remove',
		array(
			'methods'             => 'POST',
			'permission_callback' => function () {
				return current_user_can( 'edit_others_posts' );
			},
			'callback'            => function ( WP_REST_Request $request ) {
				// Removes only rules this connector stored (rollback of an approved redirect).
				$key = untrailingslashit( '/' . ltrim( (string) $request->get_param( 'from' ), '/' ) );
				$key = '' === $key ? '/' : $key;
				$map = get_option( 'scc_redirects', array() );
				unset( $map[ $key ] );
				update_option( 'scc_redirects', $map, false );
				return array( 'ok' => true );
			},
		)
	);

	register_rest_route(
		'scc/v1',
		'/indexnow-key',
		array(
			'methods'             => 'POST',
			'permission_callback' => function () {
				return current_user_can( 'edit_others_posts' );
			},
			'callback'            => function ( WP_REST_Request $request ) {
				$key = (string) $request->get_param( 'key' );
				if ( ! preg_match( '/^[a-zA-Z0-9-]{8,128}$/', $key ) ) {
					return new WP_Error( 'scc_key', 'IndexNow key must be 8-128 letters, digits or dashes.', array( 'status' => 400 ) );
				}
				update_option( 'scc_indexnow_key', $key, false );
				return array( 'ok' => true, 'key_location' => home_url( '/' . $key . '.txt' ) );
			},
		)
	);

	register_rest_route(
		'scc/v1',
		'/google-verification',
		array(
			'methods'             => 'POST',
			'permission_callback' => function () {
				return current_user_can( 'edit_others_posts' );
			},
			'callback'            => function ( WP_REST_Request $request ) {
				$code = (string) $request->get_param( 'code' );
				// Google's ownership code: letters, digits, - and _ only (it ends up in a meta tag).
				if ( ! preg_match( '/^[A-Za-z0-9_-]{20,100}$/', $code ) ) {
					return new WP_Error( 'scc_code', 'Google verification code must be 20-100 letters, digits, - or _.', array( 'status' => 400 ) );
				}
				update_option( 'scc_google_verification', $code, false );
				return array( 'ok' => true );
			},
		)
	);

	register_rest_route(
		'scc/v1',
		'/drafts',
		array(
			'methods'             => 'POST',
			'permission_callback' => function () {
				return current_user_can( 'edit_posts' );
			},
			'callback'            => 'scc_create_draft',
		)
	);

	register_rest_route(
		'scc/v1',
		'/mcp-key',
		array(
			'methods'             => 'POST',
			'permission_callback' => function () {
				return current_user_can( 'edit_others_posts' );
			},
			'callback'            => function ( WP_REST_Request $request ) {
				// The approval key SEO Command Center sends with every MCP write. Only its hash is stored.
				$key = (string) $request->get_param( 'key' );
				if ( ! preg_match( '/^[A-Za-z0-9_-]{32,128}$/', $key ) ) {
					return new WP_Error( 'scc_key', 'The approval key must be 32-128 letters, digits, - or _.', array( 'status' => 400 ) );
				}
				update_option( 'scc_mcp_key_hash', hash( 'sha256', $key ), false );
				return array( 'ok' => true );
			},
		)
	);
}
add_action( 'rest_api_init', 'scc_rest_routes' );

/**
 * POST /scc/v1/seo/{id}  body: {"fields": {"title": "...", ...}}
 * Returns the previous values so the caller can roll back.
 */
function scc_write_fields( WP_REST_Request $request ) {
	$id      = (int) $request['id'];
	$fields  = (array) $request->get_param( 'fields' );
	$allowed = array( 'title', 'meta_description', 'canonical', 'robots_meta', 'schema_jsonld', 'h1' );
	$unknown = array_diff( array_keys( $fields ), $allowed );
	if ( $unknown ) {
		return new WP_Error( 'scc_bad_field', 'Unsupported fields: ' . implode( ', ', $unknown ), array( 'status' => 400 ) );
	}
	$backend  = scc_seo_backend();
	$keys     = scc_meta_keys( $backend );
	$previous = array_intersect_key( scc_read_fields( $id ), $fields );

	foreach ( $fields as $field => $value ) {
		switch ( $field ) {
			case 'title':
			case 'meta_description':
				$value = sanitize_text_field( (string) $value );
				'' === $value ? delete_post_meta( $id, $keys[ $field ] ) : update_post_meta( $id, $keys[ $field ], $value );
				break;
			case 'canonical':
				$value = esc_url_raw( (string) $value );
				'' === $value ? delete_post_meta( $id, $keys['canonical'] ) : update_post_meta( $id, $keys['canonical'], $value );
				break;
			case 'robots_meta':
				scc_set_robots( $id, $backend, (string) $value );
				break;
			case 'schema_jsonld':
				if ( null === $value || '' === $value ) {
					delete_post_meta( $id, '_scc_schema' );
				} else {
					$json = wp_json_encode( $value );
					if ( false === $json || ! ( is_array( $value ) ) ) {
						return new WP_Error( 'scc_bad_schema', 'schema_jsonld must be a JSON object or list.', array( 'status' => 400 ) );
					}
					update_post_meta( $id, '_scc_schema', wp_slash( $json ) );
				}
				break;
			case 'h1':
				$result = wp_update_post( array( 'ID' => $id, 'post_title' => sanitize_text_field( (string) $value ) ), true );
				if ( is_wp_error( $result ) ) {
					return $result;
				}
				break;
		}
	}
	return array( 'id' => $id, 'backend' => $backend, 'previous' => $previous, 'fields' => scc_read_fields( $id ) );
}

/**
 * POST /scc/v1/drafts  body: {title, content, excerpt?, status?: draft|pending, type?: post|page, fields?}
 * Never publishes: anything other than draft/pending is refused.
 */
function scc_create_draft( WP_REST_Request $request ) {
	$status = $request->get_param( 'status' ) ? (string) $request->get_param( 'status' ) : 'draft';
	if ( ! in_array( $status, array( 'draft', 'pending' ), true ) ) {
		return new WP_Error( 'scc_status', 'Drafts can only be created as draft or pending.', array( 'status' => 400 ) );
	}
	$type = $request->get_param( 'type' ) ? (string) $request->get_param( 'type' ) : 'post';
	if ( ! in_array( $type, array( 'post', 'page' ), true ) ) {
		return new WP_Error( 'scc_type', 'type must be post or page.', array( 'status' => 400 ) );
	}
	$id = wp_insert_post(
		array(
			'post_title'   => sanitize_text_field( (string) $request->get_param( 'title' ) ),
			'post_content' => wp_kses_post( (string) $request->get_param( 'content' ) ),
			'post_excerpt' => sanitize_textarea_field( (string) $request->get_param( 'excerpt' ) ),
			'post_status'  => $status,
			'post_type'    => $type,
			'post_name'    => sanitize_title( (string) $request->get_param( 'slug' ) ),
		),
		true
	);
	if ( is_wp_error( $id ) ) {
		return $id;
	}
	$fields = (array) $request->get_param( 'fields' );
	if ( $fields ) {
		$inner = new WP_REST_Request( 'POST' );
		$inner->set_param( 'id', $id );
		$inner->set_param( 'fields', $fields );
		scc_write_fields( $inner );
	}
	return array( 'id' => $id, 'status' => $status, 'edit_link' => get_edit_post_link( $id, 'raw' ) );
}

/* ---------------------------------------------------------------------------
 * Redirects approved in SEO Command Center. Applied only when the URL would 404, so a
 * redirect can never hide a page that exists.
 * ------------------------------------------------------------------------- */
add_action(
	'template_redirect',
	function () {
		if ( ! is_404() || ! isset( $_SERVER['REQUEST_URI'] ) ) {
			return;
		}
		$map = get_option( 'scc_redirects', array() );
		if ( ! $map ) {
			return;
		}
		$path = untrailingslashit( (string) wp_parse_url( wp_unslash( $_SERVER['REQUEST_URI'] ), PHP_URL_PATH ) ); // phpcs:ignore WordPress.Security.ValidatedSanitizedInput.InputNotSanitized
		$path = '' === $path ? '/' : $path;
		if ( isset( $map[ $path ] ) ) {
			$to = $map[ $path ]['to'];
			wp_safe_redirect( '/' === $to[0] ? home_url( $to ) : $to, (int) $map[ $path ]['status'], 'SEO Command Center' );
			exit;
		}
	}
);

/* ---------------------------------------------------------------------------
 * IndexNow key file: /<key>.txt answers with the key as plain text.
 * ------------------------------------------------------------------------- */
add_action(
	'init',
	function () {
		$key = get_option( 'scc_indexnow_key' );
		if ( ! $key || ! isset( $_SERVER['REQUEST_URI'] ) ) {
			return;
		}
		$path = (string) wp_parse_url( wp_unslash( $_SERVER['REQUEST_URI'] ), PHP_URL_PATH ); // phpcs:ignore WordPress.Security.ValidatedSanitizedInput.InputNotSanitized
		if ( '/' . $key . '.txt' === $path ) {
			header( 'Content-Type: text/plain; charset=utf-8' );
			echo esc_html( $key );
			exit;
		}
	}
);

/* ---------------------------------------------------------------------------
 * Google Search Console ownership tag on the homepage (set by the Setup assistant).
 * ------------------------------------------------------------------------- */
add_action(
	'wp_head',
	function () {
		$code = get_option( 'scc_google_verification' );
		if ( $code && ( is_front_page() || is_home() ) ) {
			echo '<meta name="google-site-verification" content="' . esc_attr( $code ) . '" />' . "\n";
		}
	},
	1
);

/* ---------------------------------------------------------------------------
 * Front-end output when no SEO plugin is active (backend 'scc'), plus JSON-LD always.
 * ------------------------------------------------------------------------- */

function scc_current_id() {
	return is_singular() ? (int) get_queried_object_id() : ( is_front_page() ? (int) get_option( 'page_on_front' ) : 0 );
}

add_filter(
	'pre_get_document_title',
	function ( $title ) {
		$id = scc_current_id();
		if ( 'scc' === scc_seo_backend() && $id ) {
			$custom = get_post_meta( $id, '_scc_title', true );
			if ( $custom ) {
				return $custom;
			}
		}
		return $title;
	},
	20
);

add_filter(
	'wp_robots',
	function ( $robots ) {
		$id = scc_current_id();
		if ( 'scc' === scc_seo_backend() && $id ) {
			$value = strtolower( (string) get_post_meta( $id, '_scc_robots', true ) );
			if ( false !== strpos( $value, 'noindex' ) ) {
				$robots['noindex'] = true;
			}
			if ( false !== strpos( $value, 'nofollow' ) ) {
				$robots['nofollow'] = true;
			}
		}
		return $robots;
	}
);

add_action(
	'wp',
	function () {
		$id = scc_current_id();
		if ( 'scc' === scc_seo_backend() && $id && get_post_meta( $id, '_scc_canonical', true ) ) {
			remove_action( 'wp_head', 'rel_canonical' );
		}
	}
);

add_action(
	'wp_head',
	function () {
		$id = scc_current_id();
		if ( ! $id ) {
			return;
		}
		if ( 'scc' === scc_seo_backend() ) {
			$desc = get_post_meta( $id, '_scc_description', true );
			if ( $desc ) {
				echo '<meta name="description" content="' . esc_attr( $desc ) . '" />' . "\n";
			}
			$canonical = get_post_meta( $id, '_scc_canonical', true );
			if ( $canonical ) {
				echo '<link rel="canonical" href="' . esc_url( $canonical ) . '" />' . "\n";
			}
		}
		$schema = get_post_meta( $id, '_scc_schema', true );
		if ( $schema ) {
			$data = json_decode( $schema, true );
			if ( is_array( $data ) ) {
				// JSON_HEX_TAG keeps "</script>" inside values from closing the tag.
				echo '<script type="application/ld+json">' . wp_json_encode( $data, JSON_UNESCAPED_SLASHES | JSON_HEX_TAG ) . "</script>\n";
			}
		}
	},
	5
);

/* ---------------------------------------------------------------------------
 * WordPress 6.9+ Abilities API + the official MCP Adapter plugin
 * (github.com/WordPress/mcp-adapter). SEO Command Center can publish approved changes
 * through MCP instead of calling the REST routes directly. Every ability below runs the
 * matching REST route internally (rest_do_request), so validation and capability checks
 * stay in one place. Write abilities also need the approval key (see the header).
 * ------------------------------------------------------------------------- */

/**
 * Published posts or pages, 100 per page: [{id, link}] plus total_pages.
 */
function scc_list_content( $type, $page ) {
	$type = 'post' === $type ? 'post' : 'page';
	$page = max( 1, (int) $page );
	$query = new WP_Query(
		array(
			'post_type'           => $type,
			'post_status'         => 'publish',
			'posts_per_page'      => 100,
			'paged'               => $page,
			'fields'              => 'ids',
			'orderby'             => 'ID',
			'order'               => 'ASC',
			'ignore_sticky_posts' => true,
		)
	);
	$items = array();
	foreach ( $query->posts as $id ) {
		$items[] = array( 'id' => (int) $id, 'link' => get_permalink( $id ) );
	}
	return array(
		'type'        => $type,
		'page'        => $page,
		'items'       => $items,
		'total'       => (int) $query->found_posts,
		'total_pages' => max( 1, (int) $query->max_num_pages ),
	);
}

/**
 * Runs one of this plugin's REST routes in-process and returns its data, or a WP_Error.
 */
function scc_mcp_dispatch( $method, $route, $params = array() ) {
	$request = new WP_REST_Request( $method, $route );
	foreach ( $params as $key => $value ) {
		$request->set_param( $key, $value );
	}
	$response = rest_do_request( $request );
	$data     = $response->get_data();
	if ( $response->get_status() >= 400 ) {
		$code    = is_array( $data ) && isset( $data['code'] ) ? (string) $data['code'] : 'scc_error';
		$message = is_array( $data ) && isset( $data['message'] ) ? (string) $data['message'] : 'The request failed.';
		return new WP_Error( $code, $message, array( 'status' => $response->get_status() ) );
	}
	return $data;
}

/**
 * Write abilities: the caller must hold the approval key that only SEO Command Center knows.
 */
function scc_mcp_key_check( $input ) {
	$stored = (string) get_option( 'scc_mcp_key_hash', '' );
	if ( '' === $stored ) {
		return new WP_Error( 'scc_mcp_no_key', 'No approval key is set on this site. Connect it in SEO Command Center (Setup, Publishing connection, WordPress MCP Adapter).', array( 'status' => 403 ) );
	}
	$given = ( is_array( $input ) && isset( $input['approval_key'] ) && is_string( $input['approval_key'] ) ) ? $input['approval_key'] : '';
	if ( '' === $given || ! hash_equals( $stored, hash( 'sha256', $given ) ) ) {
		return new WP_Error( 'scc_mcp_key', 'Changes through MCP need the approval key that only SEO Command Center holds. Propose the change in SEO Command Center; the owner approves and publishes it there.', array( 'status' => 403 ) );
	}
	return true;
}

/**
 * Registers one MCP-public ability. $handler( array $input ) returns data or a WP_Error.
 */
function scc_register_mcp_ability( $name, $label, $description, $properties, $required, $write, $handler ) {
	if ( $write ) {
		// Not in "required" so that a missing key gets the clear message from scc_mcp_key_check().
		$properties['approval_key'] = array(
			'type'        => 'string',
			'description' => 'Required. The secret approval key held by SEO Command Center (set when the owner connects the site).',
		);
	}
	$schema = array( 'type' => 'object', 'default' => array() );
	if ( $properties ) {
		$schema['properties'] = $properties;
	}
	if ( $required ) {
		$schema['required'] = $required;
	}
	wp_register_ability(
		'scc-connector/' . $name,
		array(
			'label'               => $label,
			'description'         => $description . ( $write ? ' Needs the approval key from SEO Command Center; only the site owner approves changes there.' : '' ),
			'category'            => 'seo-command-center',
			'input_schema'        => $schema,
			'output_schema'       => array( 'type' => 'object' ),
			'execute_callback'    => function ( $input = array() ) use ( $write, $handler ) {
				$input = is_array( $input ) ? $input : array();
				if ( $write ) {
					$ok = scc_mcp_key_check( $input );
					if ( is_wp_error( $ok ) ) {
						return $ok;
					}
					unset( $input['approval_key'] );
				}
				return call_user_func( $handler, $input );
			},
			'permission_callback' => function () {
				// Coarse gate; each REST route then checks the exact capability for the object.
				return current_user_can( 'edit_posts' );
			},
			'meta'                => array(
				'show_in_rest' => true,
				'public'       => true,
				'mcp'          => array(
					'public' => true,
					'type'   => 'tool',
				),
				'annotations'  => array(
					'readonly'    => ! $write,
					'destructive' => false,
				),
			),
		)
	);
}

add_action(
	'wp_abilities_api_categories_init',
	function () {
		if ( ! function_exists( 'wp_register_ability_category' ) ) {
			return;
		}
		wp_register_ability_category(
			'seo-command-center',
			array(
				'label'       => 'SEO Command Center',
				'description' => 'Read and change SEO fields, drafts and redirects for changes the site owner approved in SEO Command Center.',
			)
		);
	}
);

add_action(
	'wp_abilities_api_init',
	function () {
		if ( ! function_exists( 'wp_register_ability' ) ) {
			return;
		}
		$id_prop  = array( 'id' => array( 'type' => 'integer', 'description' => 'Post or page ID.' ) );
		$obj_prop = array( 'type' => 'object', 'description' => 'SEO fields: title, meta_description, canonical, robots_meta, schema_jsonld, h1.' );

		/* ---- read abilities (no key) ---- */
		scc_register_mcp_ability(
			'info',
			'Connector info',
			'Connector and WordPress version, active SEO plugin, the connected user and roles.',
			array(),
			array(),
			false,
			function () {
				return scc_mcp_dispatch( 'GET', '/scc/v1/info' );
			}
		);
		scc_register_mcp_ability(
			'resolve-url',
			'Find the post for a URL',
			'The ID and type of the editable post or page at a URL.',
			array( 'url' => array( 'type' => 'string', 'description' => 'Full page URL.' ) ),
			array( 'url' ),
			false,
			function ( $input ) {
				return scc_mcp_dispatch( 'GET', '/scc/v1/resolve', array( 'url' => (string) $input['url'] ) );
			}
		);
		scc_register_mcp_ability(
			'read-seo-fields',
			'Read SEO fields',
			'The SEO title, meta description, canonical, robots, JSON-LD and H1 of a post or page.',
			$id_prop,
			array( 'id' ),
			false,
			function ( $input ) {
				return scc_mcp_dispatch( 'GET', '/scc/v1/seo/' . (int) $input['id'] );
			}
		);
		scc_register_mcp_ability(
			'list-content',
			'List published content',
			'Published pages or posts, 100 per page: items [{id, link}] and total_pages.',
			array(
				'type' => array( 'type' => 'string', 'enum' => array( 'page', 'post' ) ),
				'page' => array( 'type' => 'integer', 'minimum' => 1 ),
			),
			array(),
			false,
			function ( $input ) {
				$type = isset( $input['type'] ) ? (string) $input['type'] : 'page';
				$page = isset( $input['page'] ) ? (int) $input['page'] : 1;
				return scc_list_content( $type, $page );
			}
		);

		/* ---- write abilities (approval key required) ---- */
		scc_register_mcp_ability(
			'update-seo-fields',
			'Update SEO fields',
			'Change SEO fields of a post or page. Returns the previous values for rollback.',
			array_merge( $id_prop, array( 'fields' => $obj_prop ) ),
			array( 'id', 'fields' ),
			true,
			function ( $input ) {
				return scc_mcp_dispatch( 'POST', '/scc/v1/seo/' . (int) $input['id'], array( 'fields' => (array) $input['fields'] ) );
			}
		);
		scc_register_mcp_ability(
			'create-draft',
			'Create a draft',
			'Create a post or page as a draft (never published).',
			array(
				'title'   => array( 'type' => 'string' ),
				'content' => array( 'type' => 'string' ),
				'excerpt' => array( 'type' => 'string' ),
				'status'  => array( 'type' => 'string', 'enum' => array( 'draft', 'pending' ) ),
				'type'    => array( 'type' => 'string', 'enum' => array( 'post', 'page' ) ),
				'slug'    => array( 'type' => 'string' ),
				'fields'  => $obj_prop,
			),
			array( 'title', 'content' ),
			true,
			function ( $input ) {
				$params = array();
				foreach ( array( 'title', 'content', 'excerpt', 'status', 'type', 'slug', 'fields' ) as $key ) {
					if ( isset( $input[ $key ] ) ) {
						$params[ $key ] = $input[ $key ];
					}
				}
				return scc_mcp_dispatch( 'POST', '/scc/v1/drafts', $params );
			}
		);
		scc_register_mcp_ability(
			'add-redirect',
			'Add a redirect',
			'Redirect a missing URL path to another page (applied only when the path would be a 404).',
			array(
				'from'   => array( 'type' => 'string' ),
				'to'     => array( 'type' => 'string' ),
				'status' => array( 'type' => 'integer', 'enum' => array( 301, 302, 307, 308 ) ),
			),
			array( 'from', 'to', 'status' ),
			true,
			function ( $input ) {
				return scc_mcp_dispatch(
					'POST',
					'/scc/v1/redirects',
					array( 'from' => (string) $input['from'], 'to' => (string) $input['to'], 'status' => (int) $input['status'] )
				);
			}
		);
		scc_register_mcp_ability(
			'remove-redirect',
			'Remove a redirect',
			'Remove a redirect this connector stored (rollback of an approved redirect).',
			array( 'from' => array( 'type' => 'string' ) ),
			array( 'from' ),
			true,
			function ( $input ) {
				return scc_mcp_dispatch( 'POST', '/scc/v1/redirects/remove', array( 'from' => (string) $input['from'] ) );
			}
		);
		scc_register_mcp_ability(
			'set-indexnow-key',
			'Set the IndexNow key',
			'Store the IndexNow key; the site then serves /<key>.txt.',
			array( 'key' => array( 'type' => 'string' ) ),
			array( 'key' ),
			true,
			function ( $input ) {
				return scc_mcp_dispatch( 'POST', '/scc/v1/indexnow-key', array( 'key' => (string) $input['key'] ) );
			}
		);
		scc_register_mcp_ability(
			'set-google-verification',
			'Set the Google verification tag',
			"Store Google Search Console's ownership code; the homepage then outputs the verification meta tag.",
			array( 'code' => array( 'type' => 'string' ) ),
			array( 'code' ),
			true,
			function ( $input ) {
				return scc_mcp_dispatch( 'POST', '/scc/v1/google-verification', array( 'code' => (string) $input['code'] ) );
			}
		);

		/* ---- 0.2.0 name, kept for compatibility (read-only) ---- */
		wp_register_ability(
			'scc/read-seo-fields',
			array(
				'label'               => 'Read SEO fields (old name)',
				'description'         => 'Read the SEO title, meta description, canonical, robots and JSON-LD of a post or page. Same as scc-connector/read-seo-fields.',
				'category'            => 'seo-command-center',
				'input_schema'        => array(
					'type'       => 'object',
					'properties' => array( 'id' => array( 'type' => 'integer' ) ),
					'required'   => array( 'id' ),
				),
				'execute_callback'    => function ( $input ) {
					return scc_read_fields( (int) $input['id'] );
				},
				'permission_callback' => function ( $input ) {
					return current_user_can( 'edit_post', (int) $input['id'] );
				},
			)
		);
	}
);
