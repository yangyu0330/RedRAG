"""Run the actual native hook's Session boundary with an in-memory HTTP peer."""

import ast
from contextvars import ContextVar
from copy import deepcopy
import hashlib
import hmac
import json
from pathlib import Path
from types import SimpleNamespace
import unittest


class NativeInventoryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.current=ContextVar('native-test-current',default=None)
        path=Path(__file__).parents[1]/'experiments/m5_external/native_hooks.py'
        tree=ast.parse(path.read_text(encoding='utf-8'))
        self.tree,self.path=tree,path
        session=next(n for n in ast.walk(tree) if isinstance(n,ast.ClassDef) and n.name=='Session')
        module=ast.Module(body=[session],type_ignores=[])
        ns={'CURRENT':self.current,'json':json,'hashlib':hashlib,
            'mac':lambda key,domain,value:hmac.new(key,domain+value,hashlib.sha256).hexdigest()}
        exec(compile(ast.fix_missing_locations(module),str(path),'exec'),ns)
        self.Session=ns['Session']

    async def send(self,*,extra=None,missing=False,source=True,contexts=1,lose_response=False):
        question='question'
        content='<source>private text</source>\nquestion' if source else question
        messages=[{'role':'user','content':content}]
        ctx=SimpleNamespace(complete=True,context_calls=contexts,context_documents=int(source),
            annotated=[] if missing or not source else [('user',content,[('row-private',8,20,'private text')])],
            expected_messages=deepcopy(messages),calls=[],key=b'o'*32,scope={'request_id':'request-1'},wires=[],records=[])
        ctx.emit=lambda **value:ctx.records.append(value)
        class Peer:
            async def request(self,*args,**kwargs):
                if lose_response:raise OSError('synthetic response lost')
                async def read():return b'{"choices":[{"message":{"content":"answer"}}]}'
                return SimpleNamespace(status=200,read=read)
        payload={'model':'local-qwen3','messages':messages,'stream':False,'temperature':0,'max_tokens':32,'chat_template_kwargs':{'enable_thinking':False}}
        if extra is not None:payload['messages'].append(extra)
        token=self.current.set(ctx)
        try:
            try:await self.Session(Peer()).request(method='POST',url='http://wire/v1/chat/completions',data=json.dumps(payload),headers={})
            except OSError:
                if not lose_response:raise
        finally:self.current.reset(token)
        return ctx

    async def test_supported_source_and_real_no_source_path(self):
        for source in (True,False):
            ctx=await self.send(source=source)
            self.assertTrue(ctx.records[0]['complete'])
            self.assertEqual(len(ctx.records[0]['documents']),int(source))
            self.assertEqual(len(ctx.calls),1)

    async def test_messages_inserted_before_native_context_are_incomplete(self):
        function=next(n for n in ast.walk(self.tree) if isinstance(n,ast.AsyncFunctionDef) and n.name=='apply')
        async def original(*args,**kwargs):return deepcopy(args[1])
        ns={'CURRENT':self.current,'deepcopy':deepcopy,'original_apply':original,
            'middleware':SimpleNamespace(RAG_SYSTEM_CONTEXT=False)}
        exec(compile(ast.fix_missing_locations(ast.Module(body=[function],type_ignores=[])),str(self.path),'exec'),ns)
        for inserted in (False,True):
            messages=[{'role':'user','content':'question'}]
            ctx=SimpleNamespace(complete=True,expected_messages=deepcopy(messages))
            if inserted:messages.insert(0,{'role':'system','content':'untracked source'})
            token=self.current.set(ctx)
            try:await ns['apply'](None,messages)
            finally:self.current.reset(token)
            self.assertEqual(ctx.complete,not inserted)

    async def test_extra_messages_missing_annotation_multi_context_and_lost_response(self):
        for change in ({'extra':{'role':'system','content':'untracked sensitive context'}},
                       {'extra':{'role':'tool','content':'untracked tool context'}},
                       {'missing':True},{'contexts':2},{'lose_response':True}):
            with self.subTest(change=change):
                ctx=await self.send(**change)
                self.assertFalse(ctx.records[-1]['complete'])
                if 'extra' in change:
                    # A known source fact remains recorded beside uncertainty.
                    self.assertEqual(ctx.records[-1]['documents'][0]['source'],'row-private')
                if change.get('lose_response'):self.assertEqual(ctx.records[-1]['outcome'],'unknown')
