"""Local Ollama client: explicit thinking control, streaming heartbeat and budgets."""
import asyncio
import json
import os
import time
import urllib.request
import urllib.error
import http.client

class BudgetExceeded(RuntimeError):
    pass

class ModelInfrastructureError(RuntimeError):
    def __init__(self,kind,message,retryable=False):
        super().__init__(message); self.kind=kind; self.retryable=retryable

class ModelOutputError(ValueError):
    pass

def transport_error(exc):
    if isinstance(exc,ModelInfrastructureError): return exc
    if isinstance(exc,urllib.error.HTTPError):
        code=exc.code
        return ModelInfrastructureError('MODEL_AUTH' if code in (401,403) else 'MODEL_RATE_LIMIT' if code==429 else 'MODEL_HTTP',f'Model HTTP {code}',code in (408,429,500,502,503,504))
    if isinstance(exc,(TimeoutError,urllib.error.URLError,OSError,http.client.HTTPException)):
        return ModelInfrastructureError('MODEL_TRANSPORT',f'Transport failure: {type(exc).__name__}',True)
    return ModelInfrastructureError('MODEL_STREAM',f'Stream failure: {type(exc).__name__}',True)

def buffered_payload(native):
    """Map unchanged inference settings to the existing authenticated v4.1 bridge."""
    options=native['options']
    return {'model':native['model'],'messages':native['messages'],
            'stream':False,'max_tokens':options['num_predict'],
            'temperature':options['temperature'],'seed':options['seed'],
            'response_format':{'type':'json_object'}}

def buffered_request(base_url,key,payload,timeout=120):
    """Receive one complete JSON response; never treat an unfinished stream as a proposal."""
    import requests
    endpoint=base_url.rstrip('/').removesuffix('/v1')+'/v1/chat/completions'
    if not key:raise ModelInfrastructureError('MODEL_AUTH','Remote endpoint requires private LLM_API_KEY')
    try:
        # Exact client and endpoint validated by the user's WSL diagnostic.
        with requests.post(endpoint,json=payload,
             headers={'Authorization':'Bearer '+key},timeout=(15,timeout)) as response:
            if response.status_code!=200:
                code=response.status_code
                raise ModelInfrastructureError('MODEL_AUTH' if code in (401,403) else 'MODEL_RATE_LIMIT' if code==429 else 'MODEL_HTTP',
                    f'Model HTTP {code}',code in (408,429,500,502,503,504))
            result=response.json()
    except requests.RequestException as exc:
        raise ModelInfrastructureError('MODEL_TRANSPORT','Buffered request failed: '+type(exc).__name__,True) from None
    try:
        if result.get('model')!=payload['model']:raise ValueError('Model mismatch')
        choice=result['choices'][0]
        if choice['finish_reason'] not in ('stop','length'):raise ValueError('Unexpected finish reason')
        text=choice['message']['content']
        if not isinstance(text,str):raise ValueError('Invalid content')
        usage=result.get('usage',{})
        counts=[usage.get(k,0) for k in ('prompt_tokens','completion_tokens')]
        if any(type(x) is not int or x<0 for x in counts):raise ValueError('Invalid usage')
    except (KeyError,IndexError,TypeError,AttributeError,ValueError):
        raise ModelInfrastructureError('MODEL_STREAM','Malformed buffered response envelope',True) from None
    return text,{'done_reason':choice['finish_reason'],'prompt_eval_count':counts[0],'eval_count':counts[1]}


class Model:
    def __init__(self, trace, base_url, model, seed=11, max_tokens=4096, budget=65000):
        self.trace, self.base_url, self.model = trace, base_url.rstrip('/'), model
        self.seed, self.max_tokens, self.limit = seed, max_tokens, budget
        self.spent = self.calls = 0
        self.role_calls = {}
        self.transport_errors = self.transport_retries = 0

    async def ask(self, system, user, role='engineer'):
        self.role_calls[role] = self.role_calls.get(role, 0) + 1
        request_seed = self.seed + self.role_calls[role] - 1
        for attempt in range(2):
            try:
                return await self._request(system,user,role,request_seed)
            except ModelInfrastructureError as exc:
                reserve=len((system+user).encode())+self.max_tokens+512
                if attempt or not exc.retryable or self.calls>=4 or self.spent+reserve>self.limit:
                    raise
                self.transport_retries+=1
                self.trace.emit('llm_retry',role=role,failure_type=exc.kind,request_seed=request_seed)
                await asyncio.sleep(1)
    async def _request(self,system,user,role,request_seed):
        reserve = len((system + user).encode()) + self.max_tokens + 512
        if self.spent + reserve > self.limit:
            raise BudgetExceeded('Conservative per-run token reservation exceeded')
        if self.calls >= 4:
            raise BudgetExceeded('Four model calls per run limit reached')
        self.calls += 1
        payload = {
            'model': self.model,
            'messages': [{'role': 'system', 'content': system},
                         {'role': 'user', 'content': '/no_think\n' + user}],
            'think': False, 'stream': True, 'format': 'json', 'keep_alive': '30m',
            'options': {'temperature': 0.25, 'seed': request_seed,
                        'num_predict': self.max_tokens, 'num_ctx': 16384},
        }
        remote = not self.base_url.startswith(('http://127.0.0.1:', 'http://localhost:'))
        if remote and not self.base_url.startswith('https://'):
            raise ModelInfrastructureError('MODEL_ENDPOINT','Remote model endpoint must use HTTPS')
        wire=buffered_payload(payload) if remote else payload
        self.trace.emit('llm_request', role=role, call=self.calls, payload=wire,
                        transport='buffered_bridge' if remote else 'native_ndjson',
                        reserved_tokens=reserve, request_seed=request_seed)
        started = time.monotonic()
        stop = asyncio.Event()
        progress = {'characters': 0}
        async def heartbeat():
            while not stop.is_set():
                try:
                    await asyncio.wait_for(stop.wait(), timeout=20)
                except asyncio.TimeoutError:
                    print(f'  {role}: generating ({int(time.monotonic()-started)}s; {progress["characters"]} answer characters)', flush=True)
        def request():
            if remote:
                text,final=buffered_request(self.base_url,os.environ.get('LLM_API_KEY'),wire)
                progress['characters']=len(text)
                return text,final
            # Keep the original local Ollama native streaming path.
            endpoint = self.base_url.removesuffix('/v1') + '/api/chat'
            headers={'Content-Type':'application/json'}
            req = urllib.request.Request(endpoint, data=json.dumps(payload).encode(),headers=headers)
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            content, final = [], None
            with opener.open(req, timeout=480) as response:
                for line in response:
                    if time.monotonic() - started > 480:
                        raise TimeoutError('Total model generation deadline exceeded')
                    if not line.strip():
                        continue
                    chunk = json.loads(line)
                    if chunk.get('error'):
                        raise ModelInfrastructureError('MODEL_UPSTREAM','Provider returned an error event',True)
                    piece=chunk.get('message', {}).get('content', '')
                    content.append(piece)
                    progress['characters'] += len(piece)
                    if chunk.get('done'):
                        final = chunk
                        break
            if final is None:
                raise RuntimeError('Model stream ended without a final event')
            return ''.join(content), final
        task = asyncio.create_task(heartbeat())
        try:
            text, final = await asyncio.to_thread(request)
        except Exception as exc:
            self.spent += reserve
            failure=transport_error(exc)
            self.transport_errors+=1
            self.trace.emit('llm_error', role=role, failure_type=failure.kind, error=str(failure),
                            seconds=time.monotonic()-started)
            raise failure from None
        finally:
            stop.set()
            await task
        usage = final.get('prompt_eval_count', 0) + final.get('eval_count', 0)
        self.spent += usage if usage else reserve
        self.trace.emit('llm_response', role=role, content=text,
                        finish_reason=final.get('done_reason'),
                        prompt_tokens=final.get('prompt_eval_count'),
                        completion_tokens=final.get('eval_count'),
                        accounted_tokens=self.spent, seconds=round(time.monotonic()-started, 3),
                        usage_source='provider' if usage else 'conservative_reservation',
                        cost_usd=0, cost_note='No paid inference API; hardware cost not estimated')
        if final.get('done_reason') == 'length':
            raise ModelOutputError('Truncated response: output token limit reached')
        if not text.strip():
            raise ModelOutputError('Empty final model response')
        if text.strip().startswith('```'):
            text = '\n'.join(text.strip().splitlines()[1:-1])
        try: result = json.loads(text)
        except json.JSONDecodeError as exc: raise ModelOutputError('Invalid model JSON') from exc
        if not isinstance(result, dict):
            raise ModelOutputError('Expected a JSON object')
        return result
