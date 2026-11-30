"""Build Google Maps handoffs and optionally query a Routes API estimate."""
import http.client
import json
import os
import re
from urllib.parse import urlencode

from gig.provider_setup import read_private_value

MAPS_URL = 'https://www.google.com/maps/dir/?'
ROUTES_HOST = 'routes.googleapis.com'
ROUTES_PATH = '/directions/v2:computeRoutes'
TRAVEL_MODES = {
    'driving': 'DRIVE',
    'walking': 'WALK',
    'bicycling': 'BICYCLE',
    'transit': 'TRANSIT',
}


class MapsUnavailable(RuntimeError):
    """Google Routes could not supply an estimate."""


def _place(value, label):
    if not isinstance(value, str):
        raise ValueError(f'Enter a {label}.')
    value = value.strip()
    if not 1 <= len(value) <= 250 or any(ord(char) < 32 or ord(char) == 127 for char in value):
        raise ValueError(f'Enter a {label} using 1–250 characters on one line.')
    return value


def _coordinates(value):
    if not isinstance(value, dict):
        return None
    latitude, longitude = value.get('latitude'), value.get('longitude')
    if (type(latitude) not in (int, float) or type(longitude) not in (int, float)
            or not -90 <= latitude <= 90 or not -180 <= longitude <= 180):
        return None
    return {'latitude': latitude, 'longitude': longitude}


def _duration_seconds(duration):
    if not isinstance(duration, str) or not re.fullmatch(r'[0-9]{1,12}(?:\.[0-9]{1,9})?s', duration):
        raise ValueError('Invalid route duration')
    return float(duration[:-1])


def _route(origin, destination, mode, key, *, steps=False, traffic=False):
    payload = {
        'origin': {'location': {'latLng': origin}} if isinstance(origin, dict) else {'address': origin},
        'destination': {'address': destination},
        'travelMode': TRAVEL_MODES[mode],
    }
    headers = {
        'Content-Type': 'application/json',
        'X-Goog-Api-Key': key,
        'X-Goog-FieldMask': 'routes.distanceMeters,routes.duration',
    }
    if steps:
        payload['languageCode'] = 'en-IN'
        headers['X-Goog-FieldMask'] += (',routes.legs.steps.navigationInstruction,routes.legs.steps.distanceMeters'
                                       ',routes.legs.steps.endLocation.latLng,routes.legs.steps.staticDuration')
    if steps or traffic or mode in ('walking', 'bicycling'):
        headers['X-Goog-FieldMask'] += ',routes.warnings'
    if traffic:
        payload['routingPreference'] = 'TRAFFIC_AWARE'
        headers['X-Goog-FieldMask'] += ',routes.staticDuration,fallbackInfo.routingMode'
    connection = http.client.HTTPSConnection(ROUTES_HOST, timeout=12)
    try:
        connection.request('POST', ROUTES_PATH, body=json.dumps(payload).encode(), headers=headers)
        with connection.getresponse() as response:
            if response.status in (401, 403):
                raise MapsUnavailable('Google Routes rejected the key. Check API access and billing.')
            if response.status == 429:
                raise MapsUnavailable('Google Routes reached its quota. Try again later.')
            if response.status != 200:
                raise MapsUnavailable('Google Routes could not calculate an estimate for these locations.')
            result = json.loads(response.read(128 * 1024))
        routes = result.get('routes', [])
        if routes == []:
            return None
        route = routes[0]
        meters = route.get('distanceMeters', 0)
        if type(meters) is not int or meters < 0:
            raise ValueError('Invalid route estimate')
        instructions = []
        if steps:
            for leg in route.get('legs', []):
                for step in leg.get('steps', []):
                    navigation = step.get('navigationInstruction', {})
                    instruction = navigation.get('instructions')
                    if isinstance(instruction, str) and instruction.strip():
                        entry = {'instruction': instruction[:500], 'maneuver': navigation.get('maneuver'),
                                 'distance_meters': step.get('distanceMeters')}
                        endpoint = _coordinates((step.get('endLocation') or {}).get('latLng'))
                        if endpoint:
                            entry.update(end_latitude=endpoint['latitude'], end_longitude=endpoint['longitude'])
                        if step.get('staticDuration') is not None:
                            entry['duration_seconds'] = _duration_seconds(step['staticDuration'])
                        instructions.append(entry)
        warnings = route.get('warnings') or []
        route_data = {
            'distance_meters': meters,
            'duration_seconds': _duration_seconds(route.get('duration')),
            'steps': instructions[:200],
            'warnings': [warning[:500] for warning in warnings[:10] if isinstance(warning, str)],
        }
        if traffic:
            fallback = (result.get('fallbackInfo') or {}).get('routingMode')
            static_duration = route.get('staticDuration')
            route_data.update(traffic_aware=fallback in (None, 'FALLBACK_TRAFFIC_AWARE'),
                              static_duration_seconds=(_duration_seconds(static_duration)
                                                       if static_duration is not None else None))
        return route_data
    except (OSError, http.client.HTTPException, ValueError, KeyError, TypeError, IndexError,
            AttributeError) as error:
        raise MapsUnavailable('Could not read an estimate from Google Routes.') from error
    finally:
        connection.close()


def directions(origin, destination, mode='driving', *, estimate=False, steps=False, traffic=False):
    """Build a handoff locally and request a distance/time only when selected."""
    if isinstance(origin, dict):
        origin = _coordinates(origin)
        if origin is None:
            raise ValueError('The current location is invalid.')
        origin_label = f"{origin['latitude']},{origin['longitude']}"
    else:
        origin = origin_label = _place(origin, 'starting point')
    destination = _place(destination, 'destination')
    if not isinstance(mode, str) or mode not in TRAVEL_MODES:
        raise ValueError('Choose driving, walking, bicycling, or transit.')
    if type(estimate) is not bool or type(steps) is not bool or type(traffic) is not bool:
        raise ValueError('Choose whether to request a route estimate.')
    if traffic and mode != 'driving':
        raise ValueError('Traffic-aware estimates are available for driving routes.')
    url = MAPS_URL + urlencode({'api': '1', 'origin': origin_label, 'destination': destination,
                               'travelmode': mode})
    if len(url) > 2048:
        raise ValueError('The Maps link is too long. Shorten the starting point or destination.')
    result = {'url': url, 'distance_meters': None, 'duration_seconds': None,
              'estimate_status': 'not_requested', 'travel_mode': mode}
    if not (estimate or steps or traffic):
        return result
    key = os.environ.get('GIG_GOOGLE_MAPS_KEY', '').strip() or read_private_value('google-routes-key')
    if not key:
        result.update(estimate_status='unconfigured', estimate_message='Google Routes is not configured on the backend.')
        return result
    try:
        route = _route(origin, destination, mode, key, steps=steps, traffic=traffic)
    except MapsUnavailable as error:
        result.update(estimate_status='unavailable', estimate_message=str(error))
        return result
    if route is None:
        result.update(estimate_status='no_route', estimate_message='Google Routes found no matching route.')
    else:
        result.update(route, estimate_status='available')
    return result
