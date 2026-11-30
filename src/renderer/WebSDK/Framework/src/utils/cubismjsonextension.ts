/**
 * Copyright(c) Live2D Inc. All rights reserved.
 *
 * Use of this source code is governed by the Live2D Open Software license
 * that can be found at https://www.live2d.com/eula/live2d-open-software-license-agreement_en.html.
 */

import {
  JsonArray,
  JsonBoolean,
  JsonFloat,
  JsonMap,
  JsonNullvalue,
  JsonString,
  Value
} from './cubismjson';

type ParsedJsonObject = { [key: string]: ParsedJsonValue };
type ParsedJsonValue =
  | boolean
  | string
  | number
  | null
  | ParsedJsonObject
  | ParsedJsonValue[];

/**
 * CubismJsonで実装されているJsonパーサを使用せず、
 * TypeScript標準のJsonパーサなどを使用し出力された結果を
 * Cubism SDKで定義されているJSONエレメントの要素に
 * 置き換える処理をするクラス。
 */
export class CubismJsonExtension {
  static parseJsonObject(obj: Value | ParsedJsonObject, map: JsonMap): JsonMap {
    Object.keys(obj).forEach((key) => {
      if (typeof obj[key] == 'boolean') {
        const convValue = Boolean(obj[key]);
        map.put(key, new JsonBoolean(convValue));
      } else if (typeof obj[key] == 'string') {
        const convValue = String(obj[key]);
        map.put(key, new JsonString(convValue));
      } else if (typeof obj[key] == 'number') {
        const convValue = Number(obj[key]);
        map.put(key, new JsonFloat(convValue));
      } else if (obj[key] instanceof Array) {
        map.put(key, CubismJsonExtension.parseJsonArray(obj[key]));
      } else if (obj[key] instanceof Object) {
        map.put(
          key,
          CubismJsonExtension.parseJsonObject(obj[key], new JsonMap())
        );
      } else if (obj[key] == null) {
        map.put(key, new JsonNullvalue());
      } else {
        // どれにも当てはまらない場合でも処理する
        map.put(key, obj[key]);
      }
    });
    return map;
  }

  protected static parseJsonArray(obj: readonly ParsedJsonValue[]): JsonArray {
    const arr = new JsonArray();
    Object.keys(obj).forEach((key) => {
      const value = obj[Number(key)];
      if (typeof value == 'boolean') {
        const convValue = Boolean(value);
        arr.add(new JsonBoolean(convValue));
      } else if (typeof value == 'string') {
        const convValue = String(value);
        arr.add(new JsonString(convValue));
      } else if (typeof value == 'number') {
        const convValue = Number(value);
        arr.add(new JsonFloat(convValue));
      } else if (value instanceof Array) {
        arr.add(this.parseJsonArray(value));
      } else if (value instanceof Object) {
        arr.add(this.parseJsonObject(value, new JsonMap()));
      } else if (value == null) {
        arr.add(new JsonNullvalue());
      } else {
        // どれにも当てはまらない場合でも処理する
        arr.add(value);
      }
    });
    return arr;
  }
}
